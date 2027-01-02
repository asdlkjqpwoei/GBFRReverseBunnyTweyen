// Reloaded-II x64 native mod entry point. All paths are relative to this DLL.
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>
#include <reshade.hpp>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <cstring>
#include <vector>
#include "FabricFiles.hpp"

extern "C" IMAGE_DOS_HEADER __ImageBase;

namespace
{
using Path = std::filesystem::path;

Path Directory(HMODULE Module)
{
    std::wstring Buffer(32768, L'\0');
    DWORD Length = GetModuleFileNameW(Module, Buffer.data(), static_cast<DWORD>(Buffer.size()));
    if (Length == 0 || Length >= Buffer.size())
        throw std::runtime_error("No module path");
    Buffer.resize(Length);
    return Path(Buffer).parent_path();
}

// Multiple character mods can start concurrently. Share the lock across DLL copies.
class SessionLock
{
    HANDLE Mutex = nullptr;
public:
    SessionLock()
    {
        const auto Name = L"Local\\GBFR.FabricLighting." + std::to_wstring(GetCurrentProcessId());
        Mutex = CreateMutexW(nullptr, FALSE, Name.c_str());
        if (Mutex)
        {
            const DWORD Result = WaitForSingleObject(Mutex, 10000);
            if (Result == WAIT_OBJECT_0 || Result == WAIT_ABANDONED)
                return;
            CloseHandle(Mutex);
        }
        throw std::runtime_error("No startup lock");
    }

    ~SessionLock()
    {
        ReleaseMutex(Mutex);
        CloseHandle(Mutex);
    }

    SessionLock(const SessionLock &) = delete;
    SessionLock &operator=(const SessionLock &) = delete;
};

bool Matches(const Path &File, const FileInfo &Expected)
{
    std::ifstream Input(File, std::ios::binary | std::ios::ate);
    if (!Input || Input.tellg() != std::streampos(Expected.Size))
        return false;

    std::vector<unsigned char> Data(Expected.Size);
    if (!Input.seekg(0).read(reinterpret_cast<char *>(Data.data()), Expected.Size))
        return false;

    BCRYPT_ALG_HANDLE Provider = nullptr;
    if (!BCRYPT_SUCCESS(BCryptOpenAlgorithmProvider(&Provider, BCRYPT_SHA256_ALGORITHM, nullptr, 0)))
        return false;
    unsigned char Hash[32]{};
    const auto Status = BCryptHash(Provider, nullptr, 0, Data.data(), Expected.Size, Hash, sizeof(Hash));
    BCryptCloseAlgorithmProvider(Provider, 0);
    return BCRYPT_SUCCESS(Status) && std::memcmp(Expected.Hash, Hash, sizeof(Hash)) == 0;
}

void Start()
{
    const SessionLock Guard;
    const Path Root = Directory(reinterpret_cast<HMODULE>(&__ImageBase));
    const Path Fabric = Root / L"Fabric";
    const Path Runtime = Fabric / L"Runtime" / L"ReShade64.asi";
    const Path Addon = Fabric / L"GBFRFabricLighting.addon64";
    std::ofstream Log(Root / L"FabricLoader.log", std::ios::trunc);

    HMODULE Existing = reshade::internal::get_reshade_module_handle();
    if (GetModuleHandleW(Addon.filename().c_str()))
    {
        Log << "GBFRFabricLighting already loaded. No duplicate requested.\n";
        return;
    }

    if (!Matches(Addon, LightingFile))
    {
        Log << "Resource only. Missing or unexpected add-on.\n";
        return;
    }

    constexpr DWORD Search = LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32;
    if (!Existing)
    {
        const Path App = Directory(nullptr);
        if (std::filesystem::exists(App / L"dxgi.dll") ||
            std::filesystem::exists(App / L"d3d11.dll") || GetModuleHandleW(L"ReShade64.asi"))
        {
            Log << "Resource only. Preserved existing graphics proxy.\n";
            return;
        }
        if (!Matches(Runtime, RuntimeFile))
        {
            Log << "Resource only. Missing or unexpected ReShade runtime.\n";
            return;
        }

        // ASI mode uses the runtime folder by default. Never change game files,
        // process DLL search paths, the working directory or the user's preset.
        HMODULE Local = LoadLibraryExW(Runtime.c_str(), nullptr, Search);
        const auto Error = GetLastError();
        if (!Local || reshade::internal::get_reshade_module_handle() != Local)
        {
            Log << "Resource only. Runtime initialization failed " << Error << '\n';
            return;
        }
        Log << "Using bundled ReShade.\n";
    }
    else
        Log << "Reusing active ReShade.\n";

    // Register through the normal add-on API before the first device is created.
    // Both modules live until process exit. No graphics hot unloading.
    if (!GetModuleHandleW(Addon.filename().c_str()) && !LoadLibraryExW(Addon.c_str(), nullptr, Search))
    {
        const auto Error = GetLastError();
        Log << "Resource only. Add-on registration failed " << Error << '\n';
        return;
    }
    Log << "GBFRFabricLighting loaded. Check ReShade.log for D3D11 draws.\n";
}
}

extern "C" __declspec(dllexport) void ReloadedStart() noexcept
{
    try
    {
        Start();
    }
    catch (...)
    {
        OutputDebugStringW(L"GBFR Fabric Lighting startup failed. Keeping resource mod.\n");
    }
}
