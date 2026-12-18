/* btrc-native-justification: abi - selects the Windows SDK headers that declare
 * the MMDevice, WASAPI, MMCSS and kernel event ABI for the WasapiDevice and
 * EndpointChanges bindings. It declares nothing of its own. */
#ifndef BTRC_AUDIO_WASAPI_H
#define BTRC_AUDIO_WASAPI_H
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
/* Defines the IIDs, CLSIDs and property keys the bindings select, once per
 * image: the SDK marks them selectany. */
#include <initguid.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <avrt.h>
#include <functiondiscoverykeys_devpkey.h>
#include <ks.h>
#include <ksmedia.h>
#endif
