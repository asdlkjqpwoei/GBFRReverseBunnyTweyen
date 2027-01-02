#pragma once
#include <d3d11_1.h>
#include <wrl/client.h>
#include <iterator>
#include <vector>

namespace Fabric
{
using Microsoft::WRL::ComPtr;
using View = ID3D11ShaderResourceView;
using Context = ID3D11DeviceContext;

// The second output modulates only destination RGB. Keep the game's
// coverage, alpha channel, depth state, blend factors and sample mask.
struct FilterState
{
    ComPtr<ID3D11BlendState> Original, Filtered;

    bool Prepare(Context *Cmd)
    {
        ComPtr<ID3D11BlendState> Current;
        Cmd->OMGetBlendState(&Current, nullptr, nullptr);
        if (!Current)
            return false;
        if (Current.Get() == Original.Get() && Filtered)
            return true;

        D3D11_BLEND_DESC D{};
        Current->GetDesc(&D);
        auto &R = D.RenderTarget[0];
        if (D.IndependentBlendEnable || D.AlphaToCoverageEnable || !R.BlendEnable ||
            R.SrcBlend != D3D11_BLEND_SRC_ALPHA || R.DestBlend != D3D11_BLEND_INV_SRC_ALPHA ||
            R.BlendOp != D3D11_BLEND_OP_ADD || R.SrcBlendAlpha != D3D11_BLEND_ONE ||
            R.DestBlendAlpha != D3D11_BLEND_ZERO || R.BlendOpAlpha != D3D11_BLEND_OP_ADD)
            return false;

        R.DestBlend = D3D11_BLEND_SRC1_COLOR;
        ComPtr<ID3D11Device> Device;
        Cmd->GetDevice(&Device);
        if (FAILED(Device->CreateBlendState(&D, Filtered.ReleaseAndGetAddressOf())))
            return false;
        Original = Current;
        return true;
    }

    bool Switch(Context *Cmd, bool Enable) const
    {
        ComPtr<ID3D11BlendState> Current;
        float Factors[4]{};
        UINT Mask = 0;
        Cmd->OMGetBlendState(&Current, Factors, &Mask);
        const auto From = Enable ? Original.Get() : Filtered.Get();
        const auto To = Enable ? Filtered.Get() : Original.Get();
        if (!To || !From)
            return false;
        if (Current.Get() == To)
            return true;
        if (Current.Get() != From)
            return false;
        Cmd->OMSetBlendState(To, Factors, Mask);
        return true;
    }
};

// Native screen visibility from a recognized opaque character program.
// Keep one GPU allocation per device. The execution order of the recorded
// lists determines whether the additional direct light is available.

struct ShadowCopy
{
    ComPtr<ID3D11Texture2D> Image;
    ComPtr<View> Resource;
    ComPtr<ID3D11RenderTargetView> Clear;
    unsigned Last = ~0u;
    UINT Width = 0, Height = 0;

    bool Write(Context *Cmd, unsigned Frame)
    {
        if (Frame == Last)
            return false;
        ComPtr<View> Source;
        Cmd->PSGetShaderResources(3, 1, &Source);
        if (!Source)
            return false;
        D3D11_SHADER_RESOURCE_VIEW_DESC V{};
        Source->GetDesc(&V);
        if (V.ViewDimension != D3D11_SRV_DIMENSION_TEXTURE2D || V.Texture2D.MostDetailedMip ||
            V.Format != DXGI_FORMAT_R16_FLOAT || V.Texture2D.MipLevels != 1)
            return false;
        ComPtr<ID3D11Resource> Base;
        Source->GetResource(&Base);
        ComPtr<ID3D11Texture2D> Texture;
        if (FAILED(Base.As(&Texture)))
            return false;
        D3D11_TEXTURE2D_DESC D{};
        Texture->GetDesc(&D);
        D3D11_VIEWPORT Port{};
        UINT Count = 1;
        Cmd->RSGetViewports(&Count, &Port);
        if (Count != 1 || Port.TopLeftX != 0 || Port.TopLeftY != 0 ||
            Port.Width != float(D.Width) || Port.Height != float(D.Height) ||
            D.ArraySize != 1 || D.MipLevels != 1 || D.SampleDesc.Count != 1 ||
            (D.Format != DXGI_FORMAT_R16_TYPELESS && D.Format != V.Format))
            return false;

        if (!Image || D.Width != Width || D.Height != Height)
        {
            ComPtr<ID3D11Device> Device;
            Cmd->GetDevice(&Device);
            D.Format = V.Format;
            D.MipLevels = 1;
            D.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
            D.Usage = D3D11_USAGE_DEFAULT;
            D.CPUAccessFlags = D.MiscFlags = 0;
            ComPtr<ID3D11Texture2D> Next;
            ComPtr<View> SRV;
            ComPtr<ID3D11RenderTargetView> RTV;
            // A deferred consumer can execute before the first producer.
            // Zero means no extra direct light, including on a resize.
            const std::vector<unsigned short> Zeros(size_t(D.Width) * D.Height);
            const D3D11_SUBRESOURCE_DATA Initial{Zeros.data(), 2u * D.Width, 0};
            if (FAILED(Device->CreateTexture2D(&D, &Initial, &Next)) ||
                FAILED(Device->CreateShaderResourceView(Next.Get(), nullptr, &SRV)) ||
                FAILED(Device->CreateRenderTargetView(Next.Get(), nullptr, &RTV)))
                return false;
            Width = D.Width;
            Height = D.Height;
            Image = Next;
            Resource = SRV;
            Clear = RTV;
        }
        Cmd->CopySubresourceRegion(Image.Get(), 0, 0, 0, 0, Texture.Get(), 0, nullptr);
        Last = Frame;
        return true;
    }

    View *Match(const D3D11_VIEWPORT &Screen) const
    {
        return Screen.Width == float(Width) && Screen.Height == float(Height) ? Resource.Get() : nullptr;
    }

    // Clear after all submitted draws. A missing or late producer next
    // frame must never illuminate the cloth with last frame's shadow.
    void ResetFrame(ID3D11Device *Device)
    {
        if (!Clear)
            return;
        const float Zero[4]{};
        ComPtr<Context> Cmd;
        Device->GetImmediateContext(&Cmd);
        Cmd->ClearRenderTargetView(Clear.Get(), Zero);
    }
};


// Reuse only the allocation. The copy and its consumer are recorded in the
// same command list. No wait, mapping, cross-frame history or CPU readback.
struct SceneCopy
{
    ShadowCopy Shadows;
    FilterState Blend;
    ComPtr<ID3D11Texture2D> Texture;
    ComPtr<View> Input;

    bool Record(Context *Cmd, const D3D11_VIEWPORT &Screen)
    {
        ID3D11RenderTargetView *Targets[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT]{};
        Cmd->OMGetRenderTargets(UINT(std::size(Targets)), Targets, nullptr);
        ComPtr<ID3D11RenderTargetView> Target;
        Target.Attach(Targets[0]);
        bool Single = true;
        for (size_t I = 1; I < std::size(Targets); ++I)
            if (Targets[I])
            {
                Single = false;
                Targets[I]->Release();
            }
        if (!Target || !Single || !Blend.Prepare(Cmd))
            return false;

        D3D11_RENDER_TARGET_VIEW_DESC VD{};
        Target->GetDesc(&VD);
        if (VD.ViewDimension != D3D11_RTV_DIMENSION_TEXTURE2D || VD.Texture2D.MipSlice != 0 ||
            (VD.Format != DXGI_FORMAT_R11G11B10_FLOAT && VD.Format != DXGI_FORMAT_R16G16B16A16_FLOAT))
            return false;

        ComPtr<ID3D11Resource> Source;
        Target->GetResource(&Source);
        ComPtr<ID3D11Texture2D> Color;
        if (FAILED(Source.As(&Color)))
            return false;

        D3D11_TEXTURE2D_DESC D{};
        Color->GetDesc(&D);
        if (D.SampleDesc.Count != 1 || D.ArraySize != 1 || D.MipLevels != 1 ||
            D.Format != VD.Format || Screen.TopLeftX != 0 || Screen.TopLeftY != 0 ||
            Screen.Width != float(D.Width) || Screen.Height != float(D.Height))
            return false;

        D3D11_TEXTURE2D_DESC Existing{};
        if (Texture)
            Texture->GetDesc(&Existing);
        if (!Input || D.Width != Existing.Width || D.Height != Existing.Height || D.Format != Existing.Format)
        {
            ComPtr<ID3D11Device> Device;
            Cmd->GetDevice(&Device);
            D.Usage = D3D11_USAGE_DEFAULT;
            D.BindFlags = D3D11_BIND_SHADER_RESOURCE;
            D.CPUAccessFlags = D.MiscFlags = 0;
            Input.Reset();
            if (FAILED(Device->CreateTexture2D(&D, nullptr, Texture.ReleaseAndGetAddressOf())) ||
                FAILED(Device->CreateShaderResourceView(Texture.Get(), nullptr, &Input)))
                return false;
        }
        Cmd->CopyResource(Texture.Get(), Color.Get());
        return true;
    }
};

// This object belongs to one command list and only lasts for one Element batch.
struct Layer
{
    static constexpr UINT Slot = 30;
    static constexpr UINT ShadowSlot = 31;
    ComPtr<View> Before, Backing, PriorShadow, Visibility;
    FilterState Blend;
    ComPtr<ID3D11PixelShader> Original;

    bool Begin(Context *Cmd, SceneCopy &Pool, ID3D11PixelShader *Pixel)
    {
        ComPtr<ID3D11PixelShader> Current;
        UINT Instances = 0;
        Cmd->PSGetShader(&Current, nullptr, &Instances);
        if (!Original || Current.Get() != Original.Get() || Instances || !Pixel)
            return false;

        D3D11_VIEWPORT Screen{};
        UINT Count = 1;
        Cmd->RSGetViewports(&Count, &Screen);
        if (Count != 1 || !Pool.Record(Cmd, Screen))
            return false;

        Backing = Pool.Input;
        Visibility = Pool.Shadows.Match(Screen);
        Blend = Pool.Blend;
        if (!Refresh(Cmd, true, true) || !Blend.Switch(Cmd, true))
        {
            Restore(Cmd);
            return false;
        }
        Cmd->PSSetShader(Pixel, nullptr, 0);
        return true;
    }

    static bool BindView(Context *Cmd, UINT Index, ComPtr<View> &Saved, const ComPtr<View> &Desired)
    {
        Cmd->PSGetShaderResources(Index, 1, Saved.ReleaseAndGetAddressOf());
        Cmd->PSSetShaderResources(Index, 1, Desired.GetAddressOf());
        ComPtr<View> Actual;
        Cmd->PSGetShaderResources(Index, 1, &Actual);
        return Actual.Get() == Desired.Get();
    }

    // Only resave slots overwritten by the game. Always visit both slots
    // on entry, so even a failed bind can be rolled back atomically.
    bool Refresh(Context *Cmd, bool Color, bool Shadow)
    {
        const bool A = !Color || BindView(Cmd, Slot, Before, Backing);
        const bool B = !Shadow || BindView(Cmd, ShadowSlot, PriorShadow, Visibility);
        return A && B;
    }

    void Restore(Context *Cmd) const
    {
        View *Slots[] = {Before.Get(), PriorShadow.Get()};
        Cmd->PSSetShaderResources(Slot, 2, Slots);
    }

    // The engine will normally have installed the next PS already. On a
    // conflict, also reinstate the original PS for the remainder of this batch.
    bool Finish(Context *Cmd, bool Conflict = false)
    {
        Restore(Cmd);
        const bool Restored = Blend.Switch(Cmd, false);
        if (Conflict)
            Cmd->PSSetShader(Original.Get(), nullptr, 0);
        return Restored;
    }
};
}
