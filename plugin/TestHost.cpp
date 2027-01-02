// Offline ReShade registration and independent D3D11 WARP state tests.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3dcompiler.h>
#include "Lighting.hpp"
#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "d3dcompiler.lib")
#include <reshade.hpp>
#include <array>
#include <cstdio>
#include <cstring>

namespace
{
using Event = reshade::addon_event;
constexpr Event Required[] = {
    Event::init_device, Event::destroy_device, Event::init_pipeline,
    Event::init_command_list, Event::destroy_command_list, Event::reset_command_list,
    Event::bind_pipeline, Event::push_descriptors, Event::present
};
constexpr const char *Labels[] = {
    "init_device", "destroy_device", "init_pipeline",
    "init_command_list", "destroy_command_list", "reset_command_list", "bind_pipeline", "push_descriptors", "present"
};
static_assert(std::size(Required) == std::size(Labels));
static_assert(sizeof(void *) == 8);

struct Registration
{
    bool Allow = false, Live = false, Failed = false;
    uint32_t Version = 0;
    HMODULE Owner = nullptr;
    unsigned Attempts = 0, Unregistered = 0, Count = 0, Removed = 0;
    std::array<void *, std::size(Required)> Callbacks{};
};
Registration State;

bool Check(bool Value, const char *Error)
{
    if (!Value)
    {
        std::fprintf(stderr, "FAIL %s\n", Error);
        State.Failed = true;
    }
    return Value;
}

bool Owned(const void *Address)
{
    HMODULE Owner = nullptr;
    return Address && GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
        GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, static_cast<LPCWSTR>(Address), &Owner)
        && Owner == State.Owner;
}

void Metadata(const char *Name, const char *Expected)
{
    const auto Symbol = reinterpret_cast<const char *const *>(GetProcAddress(State.Owner, Name));
    if (Check(Owned(Symbol) && Owned(*Symbol) && !std::strcmp(*Symbol, Expected), Name))
        std::printf("%s=%s\n", Name, *Symbol);
}

// Exercise a separate opaque producer, then simulate a missing next frame.
bool VerifyVisibility(ID3D11Device *Device, Fabric::Context *Immediate, Fabric::SceneCopy &Pool,
                      D3D11_VIEWPORT Screen, Fabric::View *WrongFormat)
{
    using namespace Fabric;
    ComPtr<Context> Producer;
    if (FAILED(Device->CreateDeferredContext(0, &Producer)))
        return false;

    auto &Shadows = Pool.Shadows;
    Producer->RSSetViewports(1, &Screen);
    Producer->PSSetShaderResources(3, 1, &WrongFormat);
    if (Shadows.Write(Producer.Get(), 0) || Shadows.Match(Screen))
        return false;

    D3D11_TEXTURE2D_DESC D{64, 32, 1, 1, DXGI_FORMAT_R16_TYPELESS, {1, 0},
        D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    std::array<unsigned short, 64 * 32> Light{};
    Light.fill(0x3800); // half precision 0.5
    D3D11_SUBRESOURCE_DATA Initial{Light.data(), 128, 0};
    D3D11_SHADER_RESOURCE_VIEW_DESC VD{};
    VD.Format = DXGI_FORMAT_R16_FLOAT;
    VD.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    VD.Texture2D.MipLevels = 1;
    ComPtr<ID3D11Texture2D> Source, Output;
    ComPtr<View> Input;
    if (FAILED(Device->CreateTexture2D(&D, &Initial, &Source)) ||
        FAILED(Device->CreateShaderResourceView(Source.Get(), &VD, &Input)))
        return false;

    Producer->PSSetShaderResources(3, 1, Input.GetAddressOf());
    Screen.Width = 63;
    Producer->RSSetViewports(1, &Screen);
    if (Shadows.Write(Producer.Get(), 0))
        return false;
    Screen.Width = 64;
    Producer->RSSetViewports(1, &Screen);
    if (!Shadows.Write(Producer.Get(), 0) || Shadows.Write(Producer.Get(), 0) || !Shadows.Match(Screen))
        return false;
    Screen.Width = 63;
    if (Shadows.Match(Screen))
        return false;

    ComPtr<ID3D11CommandList> Commands;
    if (FAILED(Producer->FinishCommandList(FALSE, &Commands)))
        return false;
    D.Format = VD.Format;
    D.Usage = D3D11_USAGE_STAGING;
    D.BindFlags = 0;
    D.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    if (FAILED(Device->CreateTexture2D(&D, nullptr, &Output)))
        return false;

    for (int Step = 0; Step < 3; ++Step)
    {
        if (Step == 1)
            Immediate->ExecuteCommandList(Commands.Get(), FALSE);
        if (Step == 2)
            Shadows.ResetFrame(Device);
        Immediate->CopyResource(Output.Get(), Shadows.Image.Get());
        D3D11_MAPPED_SUBRESOURCE Pixels{};
        if (FAILED(Immediate->Map(Output.Get(), 0, D3D11_MAP_READ, 0, &Pixels)))
            return false;
        bool Equal = true;
        for (UINT Y = 0; Y < D.Height; ++Y)
        {
            const auto *Row = static_cast<const unsigned char *>(Pixels.pData) + Y * Pixels.RowPitch;
            for (UINT X = 0; X < D.Width; ++X)
                Equal &= reinterpret_cast<const unsigned short *>(Row)[X] == (Step == 1 ? 0x3800 : 0);
        }
        Immediate->Unmap(Output.Get(), 0);
        if (!Equal)
            return false;
    }
    return true;
}

bool VerifyLighting()
{
    using namespace Fabric;
    ComPtr<ID3D11Device> Device;
    ComPtr<Context> Immediate, Element;
    if (FAILED(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, nullptr, 0,
            D3D11_SDK_VERSION, &Device, nullptr, &Immediate)) ||
        FAILED(Device->CreateDeferredContext(0, &Element)))
        return false;

    // Different, self-contained shaders exercise the switch without any game files.
    constexpr char Code[] =
        "float4 First():SV_Target{return float4(1,0,0,1);}"
        "float4 Second():SV_Target{return float4(0,1,0,1);}";
    ComPtr<ID3DBlob> First, Second;
    ComPtr<ID3D11PixelShader> Original;
    ComPtr<ID3D11PixelShader> Filter;
    if (FAILED(D3DCompile(Code, sizeof(Code) - 1, nullptr, nullptr, nullptr, "First", "ps_5_0", 0, 0, &First, nullptr)) ||
        FAILED(D3DCompile(Code, sizeof(Code) - 1, nullptr, nullptr, nullptr, "Second", "ps_5_0", 0, 0, &Second, nullptr)) ||
        FAILED(Device->CreatePixelShader(First->GetBufferPointer(), First->GetBufferSize(), nullptr, &Original)) ||
        FAILED(Device->CreatePixelShader(Second->GetBufferPointer(), Second->GetBufferSize(), nullptr, &Filter)))
        return false;

    D3D11_VIEWPORT Screen{0, 0, 64, 32, 0, 1};
    Element->RSSetViewports(1, &Screen);
    Element->PSSetShader(Original.Get(), nullptr, 0);
    SceneCopy Pool;
    Layer Cloth;
    Cloth.Original = Original;
    if (Cloth.Begin(Element.Get(), Pool, Filter.Get()))
        return false;

    const D3D11_TEXTURE2D_DESC D{64, 32, 1, 1, DXGI_FORMAT_R11G11B10_FLOAT, {1, 0},
        D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ComPtr<ID3D11Texture2D> Color, Other, Fresh;
    ComPtr<ID3D11RenderTargetView> Target, Extra;
    ComPtr<View> Saved, Latest;
    if (FAILED(Device->CreateTexture2D(&D, nullptr, &Color)) ||
        FAILED(Device->CreateTexture2D(&D, nullptr, &Other)) ||
        FAILED(Device->CreateTexture2D(&D, nullptr, &Fresh)) ||
        FAILED(Device->CreateRenderTargetView(Color.Get(), nullptr, &Target)) ||
        FAILED(Device->CreateRenderTargetView(Other.Get(), nullptr, &Extra)) ||
        FAILED(Device->CreateShaderResourceView(Other.Get(), nullptr, &Saved)) ||
        FAILED(Device->CreateShaderResourceView(Fresh.Get(), nullptr, &Latest)))
        return false;

    D3D11_BLEND_DESC B{};
    auto &R = B.RenderTarget[0];
    R.BlendEnable = TRUE;
    R.BlendOp = R.BlendOpAlpha = D3D11_BLEND_OP_ADD;
    R.SrcBlend = D3D11_BLEND_SRC_ALPHA;
    R.DestBlend = D3D11_BLEND_INV_SRC_ALPHA;
    R.SrcBlendAlpha = D3D11_BLEND_ONE;
    R.DestBlendAlpha = D3D11_BLEND_ZERO;
    R.RenderTargetWriteMask = 15;
    ComPtr<ID3D11BlendState> Native;
    if (FAILED(Device->CreateBlendState(&B, &Native)))
        return false;

    Element->OMSetRenderTargets(1, Target.GetAddressOf(), nullptr);
    if (Cloth.Begin(Element.Get(), Pool, Filter.Get()))
        return false;
    const float Factors[4]{.125f, .25f, .75f, .875f};
    constexpr UINT Mask = 0x1f;
    Element->OMSetBlendState(Native.Get(), Factors, Mask);
    ID3D11RenderTargetView *Both[]{Target.Get(), Extra.Get()};
    Element->OMSetRenderTargets(2, Both, nullptr);
    if (Cloth.Begin(Element.Get(), Pool, Filter.Get()))
        return false;
    Element->OMSetRenderTargets(1, Both, nullptr);
    Screen.Width = 63;
    Element->RSSetViewports(1, &Screen);
    if (Cloth.Begin(Element.Get(), Pool, Filter.Get()))
        return false;

    Screen.Width = 64;
    Element->RSSetViewports(1, &Screen);
    Element->PSSetShaderResources(6, 1, Saved.GetAddressOf());
    Element->PSSetShaderResources(30, 1, Saved.GetAddressOf());
    Element->PSSetShaderResources(31, 1, Saved.GetAddressOf());
    if (!Cloth.Begin(Element.Get(), Pool, Filter.Get()) || Cloth.Visibility || !Cloth.Finish(Element.Get(), true) ||
        !VerifyVisibility(Device.Get(), Immediate.Get(), Pool, Screen, Saved.Get()))
        return false;
    if (!Cloth.Begin(Element.Get(), Pool, Filter.Get()) || Cloth.Before.Get() != Saved.Get() ||
        Cloth.PriorShadow.Get() != Saved.Get() || Cloth.Visibility.Get() != Pool.Shadows.Resource.Get())
        return false;
    ComPtr<ID3D11BlendState> Active;
    UINT CurrentMask{};
    float CurrentFactors[4]{};
    Element->OMGetBlendState(&Active, CurrentFactors, &CurrentMask);
    if (!Active || Active.Get() == Native.Get() || CurrentMask != Mask ||
        std::memcmp(CurrentFactors, Factors, sizeof(Factors)))
        return false;
    Active->GetDesc(&B);
    if (R.DestBlend != D3D11_BLEND_SRC1_COLOR || R.SrcBlend != D3D11_BLEND_SRC_ALPHA ||
        R.SrcBlendAlpha != D3D11_BLEND_ONE || R.DestBlendAlpha != D3D11_BLEND_ZERO)
        return false;

    Element->PSSetShaderResources(30, 1, Latest.GetAddressOf());
    if (!Cloth.Refresh(Element.Get(), true, false) || Cloth.PriorShadow.Get() != Saved.Get())
        return false;
    Element->PSSetShaderResources(31, 1, Latest.GetAddressOf());
    Element->OMSetBlendState(Native.Get(), Factors, Mask);
    if (!Cloth.Refresh(Element.Get(), false, true) || !Cloth.Blend.Switch(Element.Get(), true) ||
        !Cloth.Finish(Element.Get(), true))
        return false;
    ComPtr<ID3D11PixelShader> Current;
    ComPtr<View> Unchanged, Last, LastShadow;
    Element->PSGetShader(&Current, nullptr, nullptr);
    Element->PSGetShaderResources(6, 1, &Unchanged);
    Element->PSGetShaderResources(30, 1, &Last);
    Element->PSGetShaderResources(31, 1, &LastShadow);
    Element->OMGetBlendState(Active.ReleaseAndGetAddressOf(), CurrentFactors, &CurrentMask);
    if (Current.Get() != Original.Get() || Active.Get() != Native.Get() || CurrentMask != Mask ||
        Last.Get() != Latest.Get() || LastShadow.Get() != Latest.Get() || Unchanged.Get() != Saved.Get() ||
        std::memcmp(CurrentFactors, Factors, sizeof(Factors)))
        return false;

    ComPtr<ID3D11CommandList> Commands;
    if (FAILED(Element->FinishCommandList(FALSE, &Commands)))
        return false;
    Immediate->ExecuteCommandList(Commands.Get(), FALSE);
    return SUCCEEDED(Device->GetDeviceRemovedReason());
}

bool Run(const wchar_t *Path, bool Allow)
{
    State = {};
    State.Allow = Allow;
    Check(GetModuleHandleW(Path) == nullptr, "module already loaded");
    HMODULE Loaded = LoadLibraryExW(Path, nullptr, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    const DWORD Status = Loaded ? ERROR_SUCCESS : GetLastError();

    Check(State.Attempts == 1 && State.Owner && State.Version == RESHADE_API_VERSION, "registration/API");
    if (Allow && Check(Loaded != nullptr, "LoadLibraryExW"))
    {
        Check(Loaded == State.Owner && State.Live && !State.Unregistered, "module identity");
        Check(State.Count == std::size(Required), "registration count");
        Metadata("NAME", "GBFR Fabric Lighting");
        Metadata("DESCRIPTION", "Share opaque character lighting with tagged translucent fabric in Direct3D 11.");
        for (size_t I = 0; I < State.Callbacks.size(); ++I)
        {
            Check(Owned(State.Callbacks[I]), Labels[I]);
            std::printf("%s%s", I ? ", " : "events=", Labels[I]);
        }
        std::printf("\n");
    }
    if (!Allow)
    {
        Check(!Loaded && Status == ERROR_DLL_INIT_FAILED, "rejected API loaded or wrong failure reason");
        Check(!State.Count && !State.Live, "event registered after API refusal");
    }
    if (Loaded)
        Check(FreeLibrary(Loaded) != FALSE, "FreeLibrary");
    Check(!GetModuleHandleW(Path) && !State.Live, "module still active");
    if (Allow)
        Check(State.Unregistered == 1 && State.Removed == std::size(Required), "unregistration");
    else
        Check(State.Unregistered <= 1 && !State.Removed, "refusal cleanup");
    std::printf("%s %s api=%u status=%lu register=%u events=%u unregister=%u cleared=%u\n",
        State.Failed ? "FAIL" : "PASS", Allow ? "accepted" : "refused", State.Version, Status,
        State.Attempts, State.Count, State.Unregistered, State.Removed);
    return !State.Failed;
}
}

extern "C" __declspec(dllexport) bool ReShadeRegisterAddon(void *Module, uint32_t Version)
{
    State.Owner = static_cast<HMODULE>(Module);
    State.Version = Version;
    State.Failed |= !Module || Version != RESHADE_API_VERSION || State.Attempts != 0;
    ++State.Attempts;
    State.Live = State.Allow && !State.Failed;
    return State.Live;
}

extern "C" __declspec(dllexport) void ReShadeRegisterEvent(Event Type, void *Callback)
{
    ++State.Count;
    State.Failed |= !State.Live || !Callback;
    for (size_t I = 0; I < std::size(Required); ++I)
    {
        if (Required[I] != Type)
            continue;
        State.Failed |= State.Callbacks[I] != nullptr;
        State.Callbacks[I] = Callback;
        return;
    }
    State.Failed = true;
}

extern "C" __declspec(dllexport) void ReShadeUnregisterAddon(void *Module)
{
    ++State.Unregistered;
    State.Failed |= !Module || State.Owner != Module;
    // ReShade owns callback cleanup, including benign detach after failed attach.
    for (auto &Callback : State.Callbacks)
    {
        if (Callback)
            ++State.Removed;
        Callback = nullptr;
    }
    State.Live = false;
}

int wmain(int Argc, wchar_t **Argv)
{
    if (Argc != 2)
        return 2;
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    const bool Accepted = Run(Argv[1], true);
    const bool Rejected = Run(Argv[1], false);
    const bool Reloaded = Run(Argv[1], true);
    const bool Lighting = VerifyLighting();
    std::printf("%s WARP same-list HDR, dual source, viewport, MRT rejection, blend factors, PS/t30/t31 restoration, R16 visibility copy and clear\n",
        Lighting ? "PASS" : "FAIL");
    return Accepted && Rejected && Reloaded && Lighting ? 0 : 1;
}
