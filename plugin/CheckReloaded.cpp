// Isolated local D3D11 application. Never launches or modifies the game.
#define NOMINMAX
#include <windows.h>
#include <psapi.h>
#include <d3d11.h>
#include <wrl/client.h>
#include <filesystem>
#include <fstream>
#include <cstdio>
#include <string>
#include <vector>
#include <stdexcept>

namespace
{
using Microsoft::WRL::ComPtr;
using Path = std::filesystem::path;

void Require(bool Passed, const char *Check)
{
    if (!Passed)
        throw std::runtime_error(Check);
}

void VerifyModules(unsigned Expected)
{
    HMODULE Modules[2048]{};
    DWORD Size = 0;
    Require(K32EnumProcessModules(GetCurrentProcess(), Modules, sizeof(Modules), &Size) &&
            Size <= sizeof(Modules), "module inventory");
    unsigned Runtimes = 0, Addons = 0;
    for (size_t Index = 0; Index < Size / sizeof(HMODULE); ++Index)
    {
        HMODULE Module = Modules[Index];
        if (GetProcAddress(Module, "ReShadeRegisterAddon") && GetProcAddress(Module, "ReShadeUnregisterAddon"))
            ++Runtimes;
        wchar_t File[32768]{};
        Require(GetModuleFileNameW(Module, File, 32768) != 0, "module file name");
        if (!_wcsicmp(Path(File).filename().c_str(), L"GBFRFabricLighting.addon64"))
            ++Addons;
    }
    std::printf("runtimes=%u addons=%u\n", Runtimes, Addons);
    Require(Runtimes == Expected && Addons == Expected, "unexpected runtime or add-on count");
}

void CheckShader(ID3D11Device *Device, ID3D11DeviceContext *Context, ID3D11BlendState *Blend, const Path &File)
{
    std::ifstream Input(File, std::ios::binary | std::ios::ate);
    Require(Input && Input.tellg() > 0, "shader input");
    std::vector<char> Data(static_cast<size_t>(Input.tellg()));
    Require(!!Input.seekg(0).read(Data.data(), static_cast<std::streamsize>(Data.size())), "read shader");
    ComPtr<ID3D11PixelShader> PS, Active;
    Require(SUCCEEDED(Device->CreatePixelShader(Data.data(), Data.size(), nullptr, &PS)), "shader creation");

    // A non-fabric blend must remain untouched.
    Context->OMSetBlendState(nullptr, nullptr, ~0u);
    Context->PSSetShader(PS.Get(), nullptr, 0);
    Context->PSGetShader(&Active, nullptr, nullptr);
    Require(Active.Get() == PS.Get(), "unexpected replacement without compatible blending");
    Context->PSSetShader(nullptr, nullptr, 0);

    Context->OMSetBlendState(Blend, nullptr, ~0u);
    Context->PSSetShader(PS.Get(), nullptr, 0);
    Context->PSGetShader(Active.ReleaseAndGetAddressOf(), nullptr, nullptr);
    Require(Active && Active.Get() != PS.Get(), "no lighting shader replacement");
    ComPtr<ID3D11BlendState> State;
    Context->OMGetBlendState(&State, nullptr, nullptr);
    D3D11_BLEND_DESC Desc{};
    Require(!!State, "no transparent blend");
    State->GetDesc(&Desc);
    Require(Desc.RenderTarget[0].DestBlend == D3D11_BLEND_SRC1_COLOR, "missing dual-source transmission");
    ComPtr<ID3D11ShaderResourceView> HDR;
    Context->PSGetShaderResources(30, 1, &HDR);
    Require(!!HDR, "missing HDR backing");
    Context->PSSetShader(nullptr, nullptr, 0);
    Context->OMGetBlendState(State.ReleaseAndGetAddressOf(), nullptr, nullptr);
    Context->PSGetShaderResources(30, 1, HDR.ReleaseAndGetAddressOf());
    Require(State.Get() == Blend && !HDR, "unrestored draw state");
    std::printf("PSO=%zu HDR=1 dual=1 restored=1\n", Data.size());
}

void DeviceTest(const std::vector<Path> &Files)
{
    ComPtr<ID3D11Device> Device;
    ComPtr<ID3D11DeviceContext> Context;
    Require(SUCCEEDED(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
        D3D11_SDK_VERSION, &Device, nullptr, &Context)), "D3D11 hardware");
    D3D11_TEXTURE2D_DESC Texture{};
    Texture.Width = 640;
    Texture.Height = 360;
    Texture.ArraySize = Texture.MipLevels = Texture.SampleDesc.Count = 1;
    Texture.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    Texture.Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
    ComPtr<ID3D11Texture2D> Color;
    ComPtr<ID3D11RenderTargetView> Target;
    Require(SUCCEEDED(Device->CreateTexture2D(&Texture, nullptr, &Color)) &&
        SUCCEEDED(Device->CreateRenderTargetView(Color.Get(), nullptr, &Target)), "HDR target");
    D3D11_VIEWPORT Screen{0, 0, 640, 360, 0, 1};
    Context->RSSetViewports(1, &Screen);
    Context->OMSetRenderTargets(1, Target.GetAddressOf(), nullptr);
    D3D11_BLEND_DESC Desc{};
    auto &R = Desc.RenderTarget[0];
    R.BlendEnable = TRUE;
    R.SrcBlend = D3D11_BLEND_SRC_ALPHA;
    R.DestBlend = D3D11_BLEND_INV_SRC_ALPHA;
    R.SrcBlendAlpha = D3D11_BLEND_ONE;
    R.DestBlendAlpha = D3D11_BLEND_ZERO;
    R.BlendOp = R.BlendOpAlpha = D3D11_BLEND_OP_ADD;
    R.RenderTargetWriteMask = 15;
    ComPtr<ID3D11BlendState> Blend;
    Require(SUCCEEDED(Device->CreateBlendState(&Desc, &Blend)), "create blend");
    for (const auto &File : Files)
        CheckShader(Device.Get(), Context.Get(), Blend.Get(), File);
    Context->ClearState();
    Context->Flush();
}
}

int wmain(int Count, wchar_t **Args)
{
    try
    {
        SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
        Require(Count >= 5 && Count % 2 == 1, "expected mode, external runtime or dash, loader/PSO pairs");
        const bool Fallback = !wcscmp(Args[1], L"fallback");
        if (wcscmp(Args[2], L"-"))
            Require(LoadLibraryW(Args[2]) != nullptr, "existing ReShade");
        std::vector<Path> Shaders;
        for (int I = 3; I < Count; I += 2)
        {
            auto Module = LoadLibraryW(Args[I]);
            Require(Module != nullptr, "native mod load");
            auto Start = GetProcAddress(Module, "ReloadedStart");
            Require(Start != nullptr, "missing ReloadedStart");
            reinterpret_cast<void (*)()>(Start)();
            Shaders.emplace_back(Args[I + 1]);
        }
        VerifyModules(Fallback ? 0u : 1u);
        if (!Fallback)
        {
            for (int Pass = 0; Pass < 2; ++Pass)
            {
                DeviceTest(Shaders);
                VerifyModules(1);
            }
        }
        return 0;
    }
    catch (const std::exception &Error)
    {
        std::fprintf(stderr, "FAIL %s\n", Error.what());
        return 1;
    }
}
