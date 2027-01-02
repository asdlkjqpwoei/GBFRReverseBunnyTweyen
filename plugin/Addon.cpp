// ReShade D3D11 add-on. No executable patches or game address dependencies.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include "Lighting.hpp"
#include <reshade.hpp>
#include <cstring>
#include <atomic>
#include <mutex>
#include <cstdio>
#include "Programs.hpp"

namespace
{
namespace Api = reshade::api;
using Event = reshade::addon_event;
constexpr GUID Marker{0xb3225df1, 0xe0c8, 0x4d3d, {0x9c,0x08,0x13,0xfd,0xd7,0xdf,0xb2,0x55}};

constexpr GUID OpaqueMarker{0xb3225df2,0xe0c8,0x4d3d,{0x9c,0x08,0x13,0xfd,0xd7,0xdf,0xb2,0x55}};

struct __declspec(uuid("c51c8349-73ce-498a-806c-c046a493c62a")) State
{
    std::mutex Lock;
    Fabric::SceneCopy Color;
    Fabric::ComPtr<ID3D11PixelShader> Pixel;
    std::atomic<unsigned> Frames{0}, Attempted{0}, Replaced{0}, Restored{0}, Conflicts{0}, Captures{0};
    std::atomic<bool> Printed{false};
};

struct __declspec(uuid("6516932a-65bd-42b2-84fa-ed5baa54bd59")) Recording
{
    Fabric::Layer Cloth;
    bool Surface = false;
    bool Active = false;
    bool Conflict = false;
};

void Report(const State *Data, const char *Stage)
{
    char Message[240]{};
    std::snprintf(Message, sizeof(Message), "GBFR fabric: %s frame=%u replaced=%u attempted=%u restored=%u conflicts=%u captures=%u",
        Stage, Data->Frames.load(), Data->Replaced.load(), Data->Attempted.load(),
        Data->Restored.load(), Data->Conflicts.load(), Data->Captures.load());
    reshade::log::message(reshade::log::level::info, Message);
}

void Create(Api::device *Device)
{
    if (Device->get_api() != Api::device_api::d3d11)
        return;

    auto *Data = Device->create_private_data<State>();
    auto *Native = reinterpret_cast<ID3D11Device *>(Device->get_native());
    const bool Ready = SUCCEEDED(Native->CreatePixelShader(LightingCode, sizeof(LightingCode), nullptr, &Data->Pixel));
    reshade::log::message(Ready ? reshade::log::level::info : reshade::log::level::error,
        Ready ? "GBFR fabric: D3D11 lighting ready." : "GBFR fabric: pixel shader creation failed.");
}

void Destroy(Api::device *Device)
{
    if (Device->get_api() == Api::device_api::d3d11)
    {
        if (auto *Data = Device->get_private_data<State>())
            Report(Data, "exit");
        Device->destroy_private_data<State>();
    }
}

UINT Word(const uint8_t *Data)
{
    UINT Result;
    std::memcpy(&Result, Data, sizeof(Result));
    return Result;
}

// Match only known Element shaders. A padded blob uses the embedded length.
// If reflection was stripped, also accept exact known instruction streams.
UINT Identify(const Api::shader_desc &Shader)
{
    if (!Shader.code || Shader.code_size < 32 || std::memcmp(Shader.code, "DXBC", 4))
        return 0;
    const auto *Bytes = static_cast<const uint8_t *>(Shader.code);
    const UINT Length = Word(Bytes + 24);
    const UINT Parts = Word(Bytes + 28);
    if (Length < 32 || Length > Shader.code_size || !Parts || Parts > (Length - 32) / 4)
        return 0;
    for (const auto &Entry : Programs)
        if (Length == Entry.Size && !std::memcmp(Bytes + 4, Entry.Identifier, 16))
            return Length;

    for (UINT Index = 0; Index < Parts; ++Index)
    {
        const UINT Offset = Word(Bytes + 32 + Index * 4);
        if (Offset > Length - 8)
            return 0;
        if (std::memcmp(Bytes + Offset, "SHEX", 4) && std::memcmp(Bytes + Offset, "SHDR", 4))
            continue;
        const UINT Size = Word(Bytes + Offset + 4);
        if (Size < 8 || Size > Length - Offset - 8 ||
            (Size != 16524 && Size != 17168 && Size != 14116 && Size != 12036 && Size != 14444))
            return 0;
        uint64_t Hash = 14695981039346656037ULL;
        for (UINT Byte = 0; Byte < Size; ++Byte)
            Hash = (Hash ^ Bytes[Offset + 8 + Byte]) * 1099511628211ULL;
        if ((Size == 16524 && Hash == 0x42ea9fbde4855a70ULL) ||
            (Size == 17168 && Hash == 0x1e9c974094870be0ULL) ||
            (Size == 14116 && Hash == 0xaab2ecb5d4f06b69ULL) ||
            (Size == 12036 && Hash == 0xc9e8480498db7307ULL) ||
            (Size == 14444 && Hash == 0xcc41a6331eea7805ULL))
            return Length;
    }
    return 0;
}

// DXBC RDEF, D3D11 pixel shader profile 5.0 only. Confirm exact slot, type,
// dimension and single binding, never substitute an unrecognized shader.
unsigned LightingLayout(const uint8_t *Data, UINT Size)
{
    if (Size < 28 || Word(Data + 16) != 0xffff0500u)
        return 0;

    const UINT Count = Word(Data + 8);
    const UINT Table = Word(Data + 12);
    if (Table > Size || Count > (Size - Table) / 32)
        return 0;

    struct Input { UINT Slot; bool IsTexture; const char *Name; };
    static constexpr Input Required[] = {
        {3, true, "g_ShadowTexture"},
        {6, true, "g_DiffuseLocalIBL"},
        {7, true, "g_SpecularLocalIBL"},
        {11, true, "g_TextureDropShadow"},
        {29, true, "g_DiffuseAmbientAreaLight"},
        {7, false, "CharacterShaderParam"},
        {10, false, "DropShadowBuffer"},
        {6, true, "g_Mask3"},
        {7, true, "VolumeCloudAlphaMaskTexture"},
        {6, false, "CutCharacterMaterialDataBuf"},
        {13, false, "CamParam_HPixel_Buffer"},
    };

    unsigned Mask = 0;
    for (UINT Index = 0; Index < Count; ++Index)
    {
        const auto *Entry = Data + Table + Index * 32;
        const UINT Name = Word(Entry);
        const UINT Type = Word(Entry + 4);
        if (Name >= Size || Word(Entry + 24) != 1)
            continue;
        const bool IsTexture = Type == 2 && Word(Entry + 12) == 4;
        if (!IsTexture && Type != 0)
            continue;

        for (unsigned I = 0; I < std::size(Required); ++I)
        {
            const auto &Expected = Required[I];
            if (IsTexture != Expected.IsTexture || Word(Entry + 20) != Expected.Slot)
                continue;
            const size_t Length = std::strlen(Expected.Name) + 1;
            if (Length <= Size - Name && std::memcmp(Data + Name, Expected.Name, Length) == 0)
                Mask |= 1u << I;
        }
    }

    return Mask;
}

bool CharacterPass(const Api::shader_desc &Shader)
{
    if (!Shader.code || Shader.code_size < 32 || std::memcmp(Shader.code, "DXBC", 4))
        return false;
    const auto *Bytes = static_cast<const uint8_t *>(Shader.code);
    const UINT Length = Word(Bytes + 24);
    const UINT Parts = Word(Bytes + 28);
    if (Length < 32 || Length > Shader.code_size || !Parts || Parts > (Length - 32) / 4)
        return false;
    for (UINT Index = 0; Index < Parts; ++Index)
    {
        const UINT Offset = Word(Bytes + 32 + Index * 4);
        if (Offset > Length - 8)
            return false;
        if (!std::memcmp(Bytes + Offset, "RDEF", 4))
        {
            const UINT Size = Word(Bytes + Offset + 4);
            if (Size > Length - 8 - Offset)
                return false;
            const auto Layout = LightingLayout(Bytes + Offset + 8, Size);
            // Shadow + both local IBL maps + area ambient and character
            // buffers. Only the drop-shadow texture/buffer pair is optional.
            constexpr unsigned Required = 0x637, DropPair = 0x048;
            return Layout == Required || Layout == (Required | DropPair);
        }
    }
    return false;
}

void Pipeline(Api::device *Device, Api::pipeline_layout, uint32_t Count,
              const Api::pipeline_subobject *Parts, Api::pipeline PipelineHandle)
{
    if (Device->get_api() != Api::device_api::d3d11 || !PipelineHandle.handle ||
        Count != 1 || Parts[0].type != Api::pipeline_subobject_type::pixel_shader ||
        Parts[0].count != 1 || !Parts[0].data)
        return;

    const auto &Desc = *static_cast<const Api::shader_desc *>(Parts[0].data);
    const UINT Length = Identify(Desc);
    if (Length)
    {
        auto *PS = reinterpret_cast<ID3D11PixelShader *>(PipelineHandle.handle);
        PS->SetPrivateData(Marker, sizeof(Length), &Length);
    }
    else if (CharacterPass(Desc))
    {
        auto *PS = reinterpret_cast<ID3D11PixelShader *>(PipelineHandle.handle);
        UINT Yes = 1;
        PS->SetPrivateData(OpaqueMarker, sizeof(Yes), &Yes);
    }
}

void Begin(Api::command_list *List)
{
    if (List->get_device()->get_api() == Api::device_api::d3d11)
        List->create_private_data<Recording>();
}

void Finish(State *Data, Recording *Local, Fabric::Context *Cmd)
{
    Local->Surface = false;
    if (!Local->Cloth.Original)
        return;

    if (Local->Active)
    {
        ++Data->Replaced;
        if (Cmd && Local->Cloth.Finish(Cmd))
            ++Data->Restored;
        else if (Cmd)
            ++Data->Conflicts;
    }

    const unsigned Total = ++Data->Attempted;
    if (!Local->Active && Total <= Data->Replaced.load() + 4)
        Report(Data, "Element batch retained original lighting");
    if (Total == 1 || Total % 300 == 0)
        Report(Data, "HDR");
    *Local = {};
}

// Reset and destruction discard the recorded D3D11 state themselves.
void Reset(Api::command_list *List)
{
    if (List->get_device()->get_api() != Api::device_api::d3d11)
        return;
    auto *Local = List->get_private_data<Recording>();
    auto *Data = List->get_device()->get_private_data<State>();
    if (Data && Local)
        Finish(Data, Local, nullptr);
}

void End(Api::command_list *List)
{
    if (List->get_device()->get_api() == Api::device_api::d3d11)
    {
        Reset(List);
        List->destroy_private_data<Recording>();
    }
}

void Apply(State *Data, Recording *Local, Fabric::Context *Cmd)
{
    if (Local->Active || Local->Conflict || !Local->Cloth.Original)
        return;

    // HDR is copied on the consumer list even if t31 has no producer.
    // Neither the CPU nor the transparent batch waits for an opaque pass.
    std::lock_guard<std::mutex> Guard(Data->Lock);
    Local->Active = Local->Cloth.Begin(Cmd, Data->Color, Data->Pixel.Get());
    if (Local->Active && !Data->Printed.exchange(true))
    {
        char Message[192]{};
        UINT Length = 0, Size = sizeof(Length);
        Local->Cloth.Original->GetPrivateData(Marker, &Size, &Length);
        std::snprintf(Message, sizeof(Message), "GBFR fabric: Element %u same-batch HDR and dual-source transmission bound", Length);
        reshade::log::message(reshade::log::level::info, Message);
    }
}

void Conflict(State *Data, Recording *Local, Fabric::Context *Cmd)
{
    Local->Cloth.Finish(Cmd, true);
    Local->Active = false;
    Local->Conflict = true;
    ++Data->Conflicts;
}

void Descriptors(Api::command_list *List, Api::shader_stage Stages, Api::pipeline_layout, uint32_t,
                 const Api::descriptor_table_update &Update)
{
    if (Stages != Api::shader_stage::pixel || !Update.count || List->get_device()->get_api() != Api::device_api::d3d11)
        return;
    auto *Local = List->get_private_data<Recording>();
    if (!Local || !Local->Cloth.Original)
        return;

    auto *Data = List->get_device()->get_private_data<State>();
    auto *Cmd = reinterpret_cast<Fabric::Context *>(List->get_native());
    if (!Data)
        return;
    if (!Local->Active)
        Apply(Data, Local, Cmd);
    else if (Update.type == Api::descriptor_type::shader_resource_view)
    {
        constexpr UINT Color = Fabric::Layer::Slot, Shadow = Fabric::Layer::ShadowSlot;
        const bool A = Update.binding <= Color && Color - Update.binding < Update.count;
        const bool B = Update.binding <= Shadow && Shadow - Update.binding < Update.count;
        if ((A || B) && !Local->Cloth.Refresh(Cmd, A, B))
            Conflict(Data, Local, Cmd);
    }
}

void Bind(Api::command_list *List, Api::pipeline_stage Stages, Api::pipeline PipelineHandle)
{
    if (List->get_device()->get_api() != Api::device_api::d3d11)
        return;
    const bool PS = (Stages & Api::pipeline_stage::pixel_shader) == Api::pipeline_stage::pixel_shader;
    if (!PS && Stages != Api::pipeline_stage::output_merger)
        return;
    auto *Local = List->get_private_data<Recording>();
    auto *Data = List->get_device()->get_private_data<State>();
    if (!Local || !Data || !Data->Pixel)
        return;

    auto *Cmd = reinterpret_cast<Fabric::Context *>(List->get_native());
    if (!PS)
    {
        if (!Local->Active)
            Apply(Data, Local, Cmd);
        else if (!Local->Cloth.Blend.Switch(Cmd, true))
            Conflict(Data, Local, Cmd);
        return;
    }

    if (Local->Surface && Stages == Api::pipeline_stage::pixel_shader)
    {
        std::lock_guard<std::mutex> Guard(Data->Lock);
        // The PS just changed. Its predecessor's texture bindings still
        // refer to the opaque pass, before Element reuses t3.
        if (Data->Color.Shadows.Write(Cmd, Data->Frames.load()))
            ++Data->Captures;
    }
    Finish(Data, Local, Stages == Api::pipeline_stage::pixel_shader ? Cmd : nullptr);
    if (!PipelineHandle.handle || Stages != Api::pipeline_stage::pixel_shader)
        return;
    auto *Next = reinterpret_cast<ID3D11PixelShader *>(PipelineHandle.handle);
    UINT Yes = 0, Count = sizeof(Yes);
    if (SUCCEEDED(Next->GetPrivateData(OpaqueMarker, &Count, &Yes)) && Yes)
    {
        Local->Surface = true;
        return;
    }
    UINT Length = 0, Size = sizeof(Length);
    if (SUCCEEDED(Next->GetPrivateData(Marker, &Size, &Length)) && Length)
    {
        Local->Cloth.Original = Next;
        Apply(Data, Local, Cmd);
    }
}

void Present(Api::command_queue *Queue, Api::swapchain *, const Api::rect *, const Api::rect *, uint32_t, const Api::rect *)
{
    auto *Device = Queue->get_device();
    if (Device->get_api() == Api::device_api::d3d11)
        if (auto *Data = Device->get_private_data<State>())
        {
            std::lock_guard<std::mutex> Guard(Data->Lock);
            Data->Color.Shadows.ResetFrame(reinterpret_cast<ID3D11Device *>(Device->get_native()));
            ++Data->Frames;
        }
}
}

extern "C" __declspec(dllexport) const char *NAME = "GBFR Fabric Lighting";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Share opaque character lighting with tagged translucent fabric in Direct3D 11.";

BOOL WINAPI DllMain(HINSTANCE Module, DWORD Reason, LPVOID)
{
    if (Reason == DLL_PROCESS_ATTACH)
    {
        if (!reshade::register_addon(Module))
            return FALSE;

        reshade::register_event<Event::init_device>(Create);
        reshade::register_event<Event::destroy_device>(Destroy);
        reshade::register_event<Event::init_pipeline>(Pipeline);
        reshade::register_event<Event::init_command_list>(Begin);
        reshade::register_event<Event::destroy_command_list>(End);
        reshade::register_event<Event::reset_command_list>(Reset);
        reshade::register_event<Event::bind_pipeline>(Bind);
        reshade::register_event<Event::push_descriptors>(Descriptors);
        reshade::register_event<Event::present>(Present);
    }
    else if (Reason == DLL_PROCESS_DETACH)
        reshade::unregister_addon(Module);
    return TRUE;
}
