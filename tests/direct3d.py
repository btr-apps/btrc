"""Runs shaders on Windows: Microsoft's validator checks containers, and the software device of Direct3D 12 runs them.

`run` sends a folder and a list of jobs to a Windows 11 guest and gives back what the runner printed and the files
that it wrote. The runner is a small C program for Windows' own API, which zig compiles. The validator is the
dxcompiler.dll that comes with Microsoft Edge, so nothing is installed or downloaded."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

from test_gpu import find_oracle

# A job is one line: `check <container>`, `dispatch <container> <groups> <bindings...>`, or `draw <vertex container>
# <pixel container> <DXGI format> <bytes of a pixel> <first vertex> <first instance> <result> <bindings...>`, which
# draws three vertices over 16 by 16 pixels. A binding is a kind (t, u, b, c for constants in the root signature, i for a
# texture, or s for a sampler that filters), a register, `.` and its space, and `=` with a file, to which u writes its
# result, or with numbers for c. After the file of a texture come `:` and its format, width, height, depth, layers and levels.
RUNNER = r"""
#define COBJMACROS
#define INITGUID
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_6.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

DEFINE_GUID(LIBRARY_CLASS, 0x6245d6af, 0x66e0, 0x48fd, 0x80, 0xb4, 0x4d, 0x27, 0x17, 0x96, 0x74, 0x8c);
DEFINE_GUID(LIBRARY, 0xe5204dc7, 0xd18c, 0x4c3c, 0xbd, 0xfb, 0x85, 0x16, 0x73, 0x98, 0x0f, 0xe7);
DEFINE_GUID(VALIDATOR_CLASS, 0x8CA3E215, 0xF728, 0x4CF3, 0x8C, 0xDD, 0x88, 0xAF, 0x91, 0x75, 0x87, 0xA1);
DEFINE_GUID(VALIDATOR, 0xA6E82BD2, 0x1FD7, 0x4826, 0x98, 0x11, 0x28, 0x57, 0xE7, 0x97, 0xF4, 0x9A);
#define CALL(object, n, type, ...) ((type)(*(void ***)(object))[n])(object, ##__VA_ARGS__)
typedef HRESULT (WINAPI *Create)(REFCLSID, REFIID, void **);
typedef HRESULT (WINAPI *Wrap)(void *, const void *, UINT32, UINT32, void **);
typedef HRESULT (WINAPI *Validate)(void *, void *, UINT32, void **);
typedef HRESULT (WINAPI *Status)(void *, HRESULT *);
typedef HRESULT (WINAPI *Errors)(void *, void **);
typedef void *(WINAPI *Start)(void *);
typedef struct {
	char kind; UINT slot, space, count, words[6], place; char *file; size_t size; ID3D12Resource *up, *own, *back;
	D3D12_PLACED_SUBRESOURCE_FOOTPRINT parts[32];
} Binding;

static void *library, *validator;
static ID3D12Device *device;
static ID3D12CommandQueue *queue;
static const char *doing = "nothing";

static DWORD WINAPI limit(void *unused) {
	Sleep(60000);
	printf("no end after 60 s: %s\n", doing);
	fflush(stdout);
	return !TerminateProcess(GetCurrentProcess(), 1);
}
static void check(const char *what, HRESULT status) {
	if (SUCCEEDED(status)) return;
	printf("%s failed: %08lx\n", what, status);
	exit(1);
}
static char *readFile(const char *path, size_t *size) {
	FILE *file = fopen(path, "rb");
	if (!file) { printf("no file %s\n", path); exit(1); }
	fseek(file, 0, SEEK_END); *size = ftell(file); fseek(file, 0, SEEK_SET);
	char *data = calloc(1, *size + 1);
	fread(data, 1, *size, file); fclose(file);
	return data;
}
static void validate(char *path) {
	size_t size; void *blob = NULL, *result = NULL, *text = NULL; HRESULT status = E_FAIL;
	char *data = readFile(path, &size);
	check("blob", CALL(library, 6, Wrap, data, (UINT32)size, 0, &blob));
	check("validator", CALL(validator, 3, Validate, blob, 0, &result));
	CALL(result, 3, Status, &status);
	if (SUCCEEDED(status)) { printf("valid\n"); return; }
	CALL(result, 5, Errors, &text);
	printf("invalid %08lx %s\n", status, text ? (char *)CALL(text, 3, Start) : "");
}
static ID3D12Resource *resource(D3D12_HEAP_TYPE heap, D3D12_RESOURCE_DESC form, D3D12_RESOURCE_STATES state) {
	D3D12_HEAP_PROPERTIES place = {heap, 0, 0, 1, 1}; ID3D12Resource *made = NULL;
	check("resource", ID3D12Device_CreateCommittedResource(device, &place, 0, &form, state, NULL, &IID_ID3D12Resource, (void **)&made));
	return made;
}
static ID3D12Resource *buffer(D3D12_HEAP_TYPE heap, UINT64 size, char kind) {
	D3D12_RESOURCE_DESC form = {D3D12_RESOURCE_DIMENSION_BUFFER, 0, (size + 255) & ~255ull, 1, 1, 1, DXGI_FORMAT_UNKNOWN, {1, 0},
		D3D12_TEXTURE_LAYOUT_ROW_MAJOR, kind == 'u' ? D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS : 0};
	return resource(heap, form, heap == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ
		: heap == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COMMON);
}
static void texture(Binding *b) {
	char *next = strchr(b->file, ':'); UINT *w = b->words, rows[32]; UINT64 bytes[32], total;
	for (*next = 0; b->count < 6; b->count++) w[b->count] = strtoul(next + 1, &next, 10);
	D3D12_RESOURCE_DESC form = {w[3] > 1 ? D3D12_RESOURCE_DIMENSION_TEXTURE3D : D3D12_RESOURCE_DIMENSION_TEXTURE2D, 0, w[1], w[2],
		w[3] * w[4], w[5], w[0], {1, 0}, 0, 0};
	b->own = resource(D3D12_HEAP_TYPE_DEFAULT, form, D3D12_RESOURCE_STATE_COPY_DEST); b->count = w[4] * w[5];
	ID3D12Device_GetCopyableFootprints(device, &form, 0, b->count, 0, b->parts, rows, bytes, &total);
	b->up = buffer(D3D12_HEAP_TYPE_UPLOAD, total, 0);
	char *data = readFile(b->file, &b->size), *mapped;
	ID3D12Resource_Map(b->up, 0, NULL, (void **)&mapped);
	for (UINT i = 0; i < b->count; i++)
		for (UINT y = 0; y < rows[i] * b->parts[i].Footprint.Depth; y++, data += bytes[i])
			memcpy(mapped + b->parts[i].Offset + y * b->parts[i].Footprint.RowPitch, data, bytes[i]);
	ID3D12Resource_Unmap(b->up, 0, NULL);
}
static void parse(Binding *b, char *text) {
	memset(b, 0, sizeof *b);
	b->kind = text[0]; b->slot = atoi(text + 1); b->space = atoi(strchr(text, '.') + 1); b->file = strchr(text, '=') + 1;
	if (b->kind == 'c') {
		for (char *next = b->file; b->count < 4 && *next; next += *next == ',') b->words[b->count++] = strtoul(next, &next, 0);
		return;
	}
	if (b->kind == 's') return;
	if (b->kind == 'i') { texture(b); return; }
	char *data = readFile(b->file, &b->size); void *mapped;
	b->up = buffer(D3D12_HEAP_TYPE_UPLOAD, b->size, 0); b->own = buffer(D3D12_HEAP_TYPE_DEFAULT, b->size, b->kind);
	b->back = buffer(D3D12_HEAP_TYPE_READBACK, b->size, 0);
	ID3D12Resource_Map(b->up, 0, NULL, &mapped); memcpy(mapped, data, b->size); ID3D12Resource_Unmap(b->up, 0, NULL);
}
static ID3D12RootSignature *rootSignature(Binding *b, int count) {
	static D3D12_ROOT_PARAMETER all[16]; static D3D12_DESCRIPTOR_RANGE ranges[16]; static D3D12_STATIC_SAMPLER_DESC samplers[4];
	UINT used = 0, filters = 0;
	for (int n = 0; n < count; n++) {
		if (b[n].kind == 's') {
			samplers[filters++] = (D3D12_STATIC_SAMPLER_DESC){D3D12_FILTER_MIN_MAG_MIP_LINEAR, 3, 3, 3, 0, 1, 1, 0, 0, 1000, b[n].slot, b[n].space};
			continue;
		}
		UINT i = b[n].place = used++;
		if (b[n].kind == 'i') {
			ranges[i] = (D3D12_DESCRIPTOR_RANGE){D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, b[n].slot, b[n].space, 0};
			all[i].DescriptorTable = (D3D12_ROOT_DESCRIPTOR_TABLE){1, &ranges[i]};
			continue;
		}
		all[i].ParameterType = b[n].kind == 'c' ? D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS : b[n].kind == 't' ? D3D12_ROOT_PARAMETER_TYPE_SRV
			: b[n].kind == 'u' ? D3D12_ROOT_PARAMETER_TYPE_UAV : D3D12_ROOT_PARAMETER_TYPE_CBV;
		all[i].Constants.ShaderRegister = b[n].slot; all[i].Constants.RegisterSpace = b[n].space;
		if (b[n].kind == 'c') all[i].Constants.Num32BitValues = b[n].count;
	}
	D3D12_ROOT_SIGNATURE_DESC form = {used, all, filters, samplers, 0}; ID3D10Blob *text = NULL, *error = NULL; ID3D12RootSignature *made = NULL;
	check("root signature", D3D12SerializeRootSignature(&form, D3D_ROOT_SIGNATURE_VERSION_1, &text, &error));
	check("root signature", ID3D12Device_CreateRootSignature(device, 0, ID3D10Blob_GetBufferPointer(text), ID3D10Blob_GetBufferSize(text),
		&IID_ID3D12RootSignature, (void **)&made));
	return made;
}
static void change(ID3D12GraphicsCommandList *list, ID3D12Resource *what, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
	D3D12_RESOURCE_BARRIER barrier = {D3D12_RESOURCE_BARRIER_TYPE_TRANSITION, 0, {{what, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to}}};
	ID3D12GraphicsCommandList_ResourceBarrier(list, 1, &barrier);
}
static ID3D12GraphicsCommandList *begin(ID3D12PipelineState *pipeline, ID3D12RootSignature *root, Binding *b, int count, BOOL draws) {
	ID3D12CommandAllocator *memory; ID3D12GraphicsCommandList *list;
	check("allocator", ID3D12Device_CreateCommandAllocator(device, 0, &IID_ID3D12CommandAllocator, (void **)&memory));
	check("list", ID3D12Device_CreateCommandList(device, 0, 0, memory, pipeline, &IID_ID3D12GraphicsCommandList, (void **)&list));
	if (draws) ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, root);
	else ID3D12GraphicsCommandList_SetComputeRootSignature(list, root);
#define SET(name, ...) (draws ? ID3D12GraphicsCommandList_SetGraphicsRoot##name(list, b[i].place, __VA_ARGS__) \
	: ID3D12GraphicsCommandList_SetComputeRoot##name(list, b[i].place, __VA_ARGS__))
	D3D12_DESCRIPTOR_HEAP_DESC views = {D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 16, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
	ID3D12DescriptorHeap *heap; D3D12_CPU_DESCRIPTOR_HANDLE view; D3D12_GPU_DESCRIPTOR_HANDLE seen;
	check("heap", ID3D12Device_CreateDescriptorHeap(device, &views, &IID_ID3D12DescriptorHeap, (void **)&heap));
	CALL(heap, 9, void (WINAPI *)(void *, D3D12_CPU_DESCRIPTOR_HANDLE *), &view);
	CALL(heap, 10, void (WINAPI *)(void *, D3D12_GPU_DESCRIPTOR_HANDLE *), &seen);
	ID3D12GraphicsCommandList_SetDescriptorHeaps(list, 1, &heap);
	UINT step = ID3D12Device_GetDescriptorHandleIncrementSize(device, D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
	for (int i = 0; i < count; i++) {
		if (b[i].kind == 's') continue;
		if (b[i].kind == 'i') {
			for (UINT n = 0; n < b[i].count; n++) {
				D3D12_TEXTURE_COPY_LOCATION to = {b[i].own, D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX}, from = {b[i].up, D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
				to.SubresourceIndex = n; from.PlacedFootprint = b[i].parts[n];
				ID3D12GraphicsCommandList_CopyTextureRegion(list, &to, 0, 0, 0, &from, NULL);
			}
			change(list, b[i].own, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_ALL_SHADER_RESOURCE);
			ID3D12Device_CreateShaderResourceView(device, b[i].own, NULL, view);
			SET(DescriptorTable, seen);
			view.ptr += step; seen.ptr += step;
			continue;
		}
		if (b[i].kind == 'c') { SET(32BitConstants, b[i].count, b[i].words, 0); continue; }
		ID3D12GraphicsCommandList_CopyBufferRegion(list, b[i].own, 0, b[i].up, 0, b[i].size);
		change(list, b[i].own, D3D12_RESOURCE_STATE_COPY_DEST, b[i].kind == 'u' ? D3D12_RESOURCE_STATE_UNORDERED_ACCESS
			: b[i].kind == 'b' ? D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER : D3D12_RESOURCE_STATE_ALL_SHADER_RESOURCE);
		UINT64 at = ID3D12Resource_GetGPUVirtualAddress(b[i].own);
		if (b[i].kind == 't') SET(ShaderResourceView, at);
		else if (b[i].kind == 'u') SET(UnorderedAccessView, at);
		else SET(ConstantBufferView, at);
	}
	return list;
}
static void finish(ID3D12GraphicsCommandList *list, Binding *b, int count) {
	for (int i = 0; i < count; i++) if (b[i].kind == 'u') {
		change(list, b[i].own, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
		ID3D12GraphicsCommandList_CopyBufferRegion(list, b[i].back, 0, b[i].own, 0, b[i].size);
	}
	check("list", ID3D12GraphicsCommandList_Close(list));
	ID3D12CommandQueue_ExecuteCommandLists(queue, 1, (ID3D12CommandList **)&list);
	ID3D12Fence *fence;
	check("fence", ID3D12Device_CreateFence(device, 0, 0, &IID_ID3D12Fence, (void **)&fence));
	ID3D12CommandQueue_Signal(queue, fence, 1);
	for (doing = "the shader"; ID3D12Fence_GetCompletedValue(fence) < 1;) Sleep(1);
	check("device", ID3D12Device_GetDeviceRemovedReason(device));
}
static void save(const char *path, ID3D12Resource *from, UINT row, UINT step, UINT rows) {
	char *data; FILE *file = fopen(path, "wb");
	check("result", ID3D12Resource_Map(from, 0, NULL, (void **)&data));
	for (UINT i = 0; i < rows; i++) fwrite(data + i * step, 1, row, file);
	fclose(file);
}
static void dispatch(char *shader, UINT groups, Binding *b, int count) {
	D3D12_COMPUTE_PIPELINE_STATE_DESC form = {rootSignature(b, count)}; ID3D12PipelineState *pipeline;
	form.CS.pShaderBytecode = readFile(shader, &form.CS.BytecodeLength);
	doing = "the pipeline";
	check("pipeline", ID3D12Device_CreateComputePipelineState(device, &form, &IID_ID3D12PipelineState, (void **)&pipeline));
	ID3D12GraphicsCommandList *list = begin(pipeline, form.pRootSignature, b, count, FALSE);
	ID3D12GraphicsCommandList_Dispatch(list, groups, 1, 1);
	finish(list, b, count);
	for (int i = 0; i < count; i++) if (b[i].kind == 'u') save(b[i].file, b[i].back, b[i].size, 0, 1);
	printf("ran\n");
}
static void draw(char **w, Binding *b, int count) {
	enum { SIZE = 16, STEP = 256 };
	D3D12_GRAPHICS_PIPELINE_STATE_DESC form = {rootSignature(b, count)}; ID3D12PipelineState *pipeline;
	form.VS.pShaderBytecode = readFile(w[1], &form.VS.BytecodeLength); form.PS.pShaderBytecode = readFile(w[2], &form.PS.BytecodeLength);
	form.BlendState.RenderTarget[0].RenderTargetWriteMask = 15; form.SampleMask = ~0u; form.SampleDesc.Count = 1;
	form.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID; form.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
	form.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE; form.NumRenderTargets = 1; form.RTVFormats[0] = atoi(w[3]);
	doing = "the pipeline";
	check("pipeline", ID3D12Device_CreateGraphicsPipelineState(device, &form, &IID_ID3D12PipelineState, (void **)&pipeline));
	D3D12_RESOURCE_DESC texture = {D3D12_RESOURCE_DIMENSION_TEXTURE2D, 0, SIZE, SIZE, 1, 1, atoi(w[3]), {1, 0}, 0,
		D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET};
	ID3D12Resource *target = resource(D3D12_HEAP_TYPE_DEFAULT, texture, D3D12_RESOURCE_STATE_RENDER_TARGET);
	ID3D12Resource *back = buffer(D3D12_HEAP_TYPE_READBACK, STEP * SIZE, 0);
	D3D12_DESCRIPTOR_HEAP_DESC views = {D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 1, 0, 0}; ID3D12DescriptorHeap *heap; D3D12_CPU_DESCRIPTOR_HANDLE view;
	check("heap", ID3D12Device_CreateDescriptorHeap(device, &views, &IID_ID3D12DescriptorHeap, (void **)&heap));
	CALL(heap, 9, void (WINAPI *)(void *, D3D12_CPU_DESCRIPTOR_HANDLE *), &view);
	ID3D12Device_CreateRenderTargetView(device, target, NULL, view);
	ID3D12GraphicsCommandList *list = begin(pipeline, form.pRootSignature, b, count, TRUE);
	D3D12_VIEWPORT port = {0, 0, SIZE, SIZE, 0, 1}; D3D12_RECT clip = {0, 0, SIZE, SIZE}; float none[4] = {0};
	ID3D12GraphicsCommandList_RSSetViewports(list, 1, &port); ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &clip);
	ID3D12GraphicsCommandList_OMSetRenderTargets(list, 1, &view, 0, NULL);
	ID3D12GraphicsCommandList_ClearRenderTargetView(list, view, none, 0, NULL);
	ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
	ID3D12GraphicsCommandList_DrawInstanced(list, 3, 1, atoi(w[5]), atoi(w[6]));
	change(list, target, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
	D3D12_TEXTURE_COPY_LOCATION from = {target, D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX}, to = {back, D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
	to.PlacedFootprint.Footprint = (D3D12_SUBRESOURCE_FOOTPRINT){atoi(w[3]), SIZE, SIZE, 1, STEP};
	ID3D12GraphicsCommandList_CopyTextureRegion(list, &to, 0, 0, 0, &from, NULL);
	finish(list, b, count);
	save(w[7], back, SIZE * atoi(w[4]), STEP, SIZE);
	printf("ran\n");
}
int main(int argc, char **argv) {
	Create create = (Create)GetProcAddress(LoadLibraryA(argv[1]), "DxcCreateInstance");
	check("library", create(&LIBRARY_CLASS, &LIBRARY, &library)); check("validator", create(&VALIDATOR_CLASS, &VALIDATOR, &validator));
	char *words[32]; Binding bindings[16]; int count = 0, used = 0;
	for (char *word = strtok(argv[2], " "); word; word = strtok(NULL, " ")) words[count++] = word;
	if (!strcmp(words[0], "check")) { validate(words[1]); return 0; }
	CreateThread(NULL, 0, limit, NULL, 0, NULL);
	IDXGIFactory4 *factory; IDXGIAdapter *software; D3D12_COMMAND_QUEUE_DESC form = {0};
	check("factory", CreateDXGIFactory2(0, &IID_IDXGIFactory4, (void **)&factory));
	check("adapter", IDXGIFactory4_EnumWarpAdapter(factory, &IID_IDXGIAdapter, (void **)&software));
	check("device", D3D12CreateDevice((IUnknown *)software, D3D_FEATURE_LEVEL_11_0, &IID_ID3D12Device, (void **)&device));
	check("queue", ID3D12Device_CreateCommandQueue(device, &form, &IID_ID3D12CommandQueue, (void **)&queue));
	BOOL draws = !strcmp(words[0], "draw");
	for (int i = draws ? 8 : 3; i < count; i++) parse(&bindings[used++], words[i]);
	if (draws) draw(words, bindings, used);
	else dispatch(words[1], atoi(words[2]), bindings, used);
	return 0;
}
"""

COMMAND = r"""
Expand-Archive work.zip . -Force
$dll = Get-ChildItem "C:\Program Files (x86)\Microsoft\Edge*" -Recurse -Filter dxcompiler.dll | Select-Object -First 1
Get-Content jobs.txt | ForEach-Object { "== $_"; & .\run.exe $dll.FullName $_; if ($LASTEXITCODE) { "exit code $LASTEXITCODE" } }
Compress-Archive -Path jobs.txt, *.out -DestinationPath results.zip -Force
"== results"
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$pwd\results.zip"), "InsertLineBreaks")
cmd /c exit 0
"""


def run(script: str, folder: Path, jobs: list[str], seconds: int = 600, wait: int = 7200) -> dict[str, str]:
    """Runs the jobs in a guest of their own: what each printed. The files that they wrote are in the folder afterwards.
    `script` is `windows-live.sh` or one with the same `once <folder> <seconds> <command>`, which waits for its turn."""
    zig = shutil.which("zig") or find_oracle("/nix/store/*-zig-0*/bin/zig")
    assert zig, "zig compiles the program that runs the shaders"
    (folder / "run.c").write_text(RUNNER)
    subprocess.run([zig, "cc", "-target", "x86_64-windows-gnu", "-O1", "-w", "-o", "run.exe", "run.c", "-ld3d12", "-ldxgi"],
                   cwd=folder, check=True, timeout=600, env=os.environ | {"ZIG_GLOBAL_CACHE_DIR": str(folder.parent / "zig")})
    (folder / "jobs.txt").write_text("\n".join(jobs) + "\n")
    sent = folder.parent / "sent"
    sent.mkdir()
    with zipfile.ZipFile(sent / "work.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.iterdir()):
            archive.write(path, path.name)
    done = subprocess.run(["bash", script, "once", str(sent), str(seconds), COMMAND], capture_output=True, text=True,
                          errors="replace", timeout=wait)
    printed, _, results = done.stdout.replace("\r", "").partition("== results\n")
    assert done.returncode == 0 and results, f"{printed[-2000:]}{done.stderr[-2000:]}"
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(results))) as archive:
        archive.extractall(folder)
    return {job: text.partition("\n")[2].strip() for job, text in zip(jobs, printed.split("== ")[1:], strict=True)}
