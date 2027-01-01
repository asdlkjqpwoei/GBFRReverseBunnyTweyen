"""Recompile Tweyen's fabric pixel shader with the Windows D3D compiler."""

import argparse
import ctypes
import hashlib
from pathlib import Path
import sys

Root = Path(__file__).resolve().parents[1]
Source = Root / "source/pl2300/shaders/ps_elementallookdev.hlsl"
Packaged = Source.with_suffix(".pso")
Pointer = ctypes.c_void_p
Length = ctypes.c_size_t
Strictness = 1 << 11
OptimizationLevel3 = 1 << 15

def ConsumeBlob(Blob):
    """Copy an ID3DBlob and release the compiler's reference."""

    if not Blob:
        return b""

    Methods = ctypes.cast(Blob, ctypes.POINTER(ctypes.POINTER(Pointer)))[0]
    Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, Pointer)(Methods[2])

    try:
        Address = ctypes.WINFUNCTYPE(Pointer, Pointer)(Methods[3])(Blob)
        Size = ctypes.WINFUNCTYPE(Length, Pointer)(Methods[4])(Blob)
        return ctypes.string_at(Address, Size)
    finally:
        Release(Blob)

def Compile(FilePath):

    if sys.platform != "win32":
        raise OSError("This check requires Windows and D3DCompiler_47.dll")

    # LOAD_LIBRARY_SEARCH_SYSTEM32 keeps the compiler independent of the working directory.
    Compiler = ctypes.WinDLL("D3DCompiler_47.dll", winmode=0x800)
    CompileShader = Compiler.D3DCompile
    CompileShader.argtypes = (
        ctypes.c_char_p, Length, ctypes.c_char_p, Pointer, Pointer, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(Pointer), ctypes.POINTER(Pointer),
    )
    CompileShader.restype = ctypes.c_long

    Data = FilePath.read_bytes()
    Program = Pointer()
    Messages = Pointer()
    Status = CompileShader(
        Data, len(Data), FilePath.name.encode("utf-8"), None, None, b"Main", b"ps_5_0",
        Strictness | OptimizationLevel3, 0, ctypes.byref(Program), ctypes.byref(Messages),
    )
    Diagnostics = ConsumeBlob(Messages).rstrip(b"\0")
    Result = ConsumeBlob(Program)

    if Diagnostics:
        print(Diagnostics.decode("utf-8", errors="replace").rstrip(), file=sys.stderr)

    if Status < 0 or not Result.startswith(b"DXBC"):
        raise ValueError(f"D3DCompile failed with HRESULT 0x{Status & 0xFFFFFFFF:08X}")

    return Result

def Main():
    Parser = argparse.ArgumentParser(description=__doc__)
    Parser.add_argument("--output", type=Path, metavar="FILE", help="Write a new candidate instead of comparing bytes")
    Output = Parser.parse_args().output

    if Output is not None and Output.resolve() in (Source.resolve(), Packaged.resolve()):
        raise ValueError("Choose a new file outside the packaged shader inputs")

    Program = Compile(Source)
    Digest = hashlib.sha256(Program).hexdigest()

    if Output is not None:
        Output.parent.mkdir(parents=True, exist_ok=True)

        with Output.open("xb") as Stream:
            Stream.write(Program)

        print("Candidate", Output, len(Program), Digest)
        return 0

    Reference = Packaged.read_bytes()

    if Program != Reference:
        print("Fabric pixel shader differs from the packaged program", file=sys.stderr)
        print("Compiled", Digest, file=sys.stderr)
        print("Packaged", hashlib.sha256(Reference).hexdigest(), file=sys.stderr)
        return 1

    print("Verified", Packaged.name, len(Program), Digest)
    return 0

if __name__ == "__main__":

    try:
        sys.exit(Main())
    except (OSError, ValueError) as Error:
        print(Error, file=sys.stderr)
        sys.exit(2)
