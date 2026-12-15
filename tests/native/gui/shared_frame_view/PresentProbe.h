#ifndef BTRC_SHARED_FRAME_PRESENT_PROBE_H
#define BTRC_SHARED_FRAME_PRESENT_PROBE_H

#include "../../../../src/stdlib/UI/Native/Shim/ShimBuiltinNames.h"
#include "../../../../src/stdlib/UI/Native/Windows/Win32ShimPrivate.h"
#include <d3d11_1.h>
#include <stdio.h>

/* Injected only into the viewer's shared-frame provider. Queue two pixels
 * from the destination before Present rotates the flip chain. Map them
 * only after the real Present succeeds. Desktop overlays never enter it. */
static HRESULT observePresent(IDXGISwapChain1 *chain, UINT interval, UINT flags) {
	HWND canvas = NULL;
	RECT area;
	ID3D11Texture2D *back = NULL, *samples = NULL;
	ID3D11Device *device = NULL;
	ID3D11DeviceContext *context = NULL;
	D3D11_TEXTURE2D_DESC frame = {0};
	HRESULT status = IDXGISwapChain1_GetHwnd(chain, &canvas);
	if (SUCCEEDED(status) && (!IsWindowVisible(canvas) || !GetClientRect(canvas, &area) ||
	                          area.right <= 0 || area.bottom <= 0)) { status = E_FAIL; }
	if (SUCCEEDED(status)) {
		status = IDXGISwapChain1_GetBuffer(chain, 0, &IID_ID3D11Texture2D, (void **)&back);
	}
	if (SUCCEEDED(status)) {
		ID3D11Texture2D_GetDesc(back, &frame);
		if (frame.Format != DXGI_FORMAT_B8G8R8A8_UNORM || frame.Height < 2) { status = E_INVALIDARG; }
	}
	if (SUCCEEDED(status)) {
		ID3D11Texture2D_GetDevice(back, &device);
		ID3D11Device_GetImmediateContext(device, &context);
		D3D11_TEXTURE2D_DESC desc = {0};
		desc.Width = desc.ArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
		desc.Height = 2;
		desc.Format = frame.Format;
		desc.Usage = D3D11_USAGE_STAGING;
		desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
		status = ID3D11Device_CreateTexture2D(device, &desc, NULL, &samples);
	}
	if (SUCCEEDED(status)) {
		for (UINT row = 0; row < 2; ++row) {
			UINT x = frame.Width / 2, y = (2 * row + 1) * frame.Height / 4;
			D3D11_BOX pixel = {x, y, 0, x + 1, y + 1, 1};
			ID3D11DeviceContext_CopySubresourceRegion(context, (ID3D11Resource *)samples, 0, 0, row, 0,
			                                           (ID3D11Resource *)back, 0, &pixel);
		}
	}
	if (back) { ID3D11Texture2D_Release(back); }

	HRESULT presented = IDXGISwapChain1_Present(chain, interval, flags);
	if (presented == S_OK && SUCCEEDED(status)) {
		D3D11_MAPPED_SUBRESOURCE data;
		status = ID3D11DeviceContext_Map(context, (ID3D11Resource *)samples, 0, D3D11_MAP_READ, 0, &data);
		if (SUCCEEDED(status)) {
			const unsigned char *top = data.pData, *bottom = top + data.RowPitch;
			printf("dxgi %u %u %02x%02x%02x %02x%02x%02x\n", frame.Width, frame.Height,
			       top[2], top[1], top[0], bottom[2], bottom[1], bottom[0]);
			fflush(stdout);
			ID3D11DeviceContext_Unmap(context, (ID3D11Resource *)samples, 0);
		}
	}
	if (FAILED(status)) { fprintf(stderr, "DXGI canvas readback failed: 0x%08lx\n", (unsigned long)status); }
	if (samples) { ID3D11Texture2D_Release(samples); }
	if (context) { ID3D11DeviceContext_Release(context); }
	if (device) { ID3D11Device_Release(device); }
	return presented;
}

#undef IDXGISwapChain1_Present
#define IDXGISwapChain1_Present observePresent

#endif
