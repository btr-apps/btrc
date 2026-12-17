"""Native provider translation units and their private host ABI projections."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from . import GeneratedArtifact, GeneratedSourceError

if TYPE_CHECKING:
    from src.compiler.python.ir.nodes import IRFunctionDecl, IRModule


_DRIVER = "src/runtime/gpu/DriverPolicy.btrc"
_DRIVER_TYPES = "src/runtime/gpu/DriverTypes.btrc"
_DRIVER_DIAGNOSTICS = "src/runtime/gpu/DriverDiagnostics.btrc"

_WINDOWS_PATTERNS = {
    "MatchBytesPolicy": None,
    "GlobPolicy": ("glob.h", "GLOB"),
    "FnmatchPolicy": ("fnmatch.h", "FNM"),
    "RegexPolicy": ("regex.h", "REG"),
}
_WINDOWS_OVERLAYS = {*_WINDOWS_PATTERNS, "WinPathPolicy"}


def _driver_types(
    root: Path, *, public: bool = False, implementation: str = ""
) -> tuple[str, set[str]]:
    """Share typed descriptors and dispatch signatures across every GPU provider."""
    gpu = root / "src/runtime/gpu"
    header = (gpu / "btrc_gpu_driver.h").read_text(encoding="utf-8")
    # Keep the public preprocessor feature switches available to C callers.
    constants = [
        f"enum {{ {name} = {value} }};"
        for name, value in re.findall(
            r"^#define (BTRC_GPU_\w+) (\d+u?)\b", header, re.MULTILINE
        )
    ]
    types = (gpu / "DriverTypes.btrc").read_text(encoding="utf-8")
    if public:
        return "\n".join([*constants, types]), set()
    types = types.partition("@noThrow")[0]
    # Providers exchange fixed-width words (including bitwise combinations).
    # The public header retains the C enum types and their exported names.
    typed = set(re.findall(r"^@noThrow\s+enum (BtrcGpu\w+)\b", implementation, re.M))

    def project(match: re.Match[str]) -> str:
        if match[1] in typed:
            return match[0]
        return "enum {" if match[2] else "uint32_t"

    types = re.sub(r"\benum (BtrcGpu\w+)\b(\s*\{)?", project, types)
    return "\n".join([*constants, types]), _external_records(types) | typed


def _export_enum_members(module: IRModule) -> None:
    """Preserve public C constant names without the compiler's enum prefix."""
    for enum in module.enum_defs:
        if enum.name:
            for entry in enum.values:
                entry.name = entry.name.removeprefix(enum.name + "_")


def _driver_abi_names(
    module: IRModule, *, public: bool, external: set[str]
) -> dict[str, str]:
    """Use one public spelling for enum members and shared callback signatures."""
    callbacks = {decl.name: decl for decl in module.function_pointer_typedefs}
    names = {}
    for record in module.struct_defs:
        if not public and record.name not in external:
            continue
        for field in record.fields:
            key = str(field.c_type)
            if key not in callbacks:
                continue
            if field.name == "buffer_wrap_host":
                release = str(callbacks[key].param_types[3])
                names[release] = "BtrcGpuHostRelease"
            if field.name == "cpuEval":
                names[key] = "BtrcGpuCpuStageFn"
            names.setdefault(key, f"{record.name}_{field.name}_fn")
    if public:
        # Only the two header helpers are exported. Synthetic enum methods
        # are internal to btrc and must not become part of the C interface.
        for functions in (module.function_decls, module.function_defs):
            functions[:] = [fn for fn in functions if fn.name.startswith("gpu_")]
            for fn in functions:
                fn.name = "btrc_" + fn.name
        _export_enum_members(module)
    else:
        # The host already includes the public declarations.
        external.update(names)
        module.function_pointer_typedefs = [
            item for item in module.function_pointer_typedefs if item.name not in names
        ]
        for enum in module.enum_defs:
            if enum.name and enum.name in external:
                for entry in enum.values:
                    names[entry.name] = entry.name.removeprefix(enum.name + "_")
                for functions in (module.function_decls, module.function_defs):
                    functions[:] = [
                        fn for fn in functions if fn.name != enum.name + "_toString"
                    ]
    return names


def _toolkit_abi(
    module: IRModule, *, public: bool, external: set[str]
) -> tuple[dict[str, str], str, str]:
    """Derive linked-in symbol aliases and toolkit forwarding lists from the same ABI."""
    callbacks = {item.name: item for item in module.function_pointer_typedefs}
    names = {}
    aliases = []
    lists = []
    families = []
    toolkit = next(
        record for record in module.struct_defs if record.name == "BtrcShimToolkit"
    )
    members = {
        str(field.c_type).removeprefix("const ").rstrip("* "): field.name
        for field in toolkit.fields
    }
    for record in module.struct_defs:
        if not public and record.name not in external:
            continue
        family = re.fullmatch(r"BtrcShim(\w+)Family", record.name)
        rows = []
        for field in record.fields:
            key = str(field.c_type)
            if key not in callbacks:
                continue
            fn = callbacks[key]
            stem = f"{record.name}_{field.name}"
            names.setdefault(key, stem + "_fn")
            for i, param in enumerate(fn.param_types):
                if str(param) in callbacks:
                    names.setdefault(str(param), f"{stem}_arg{i}_fn")
            if not public or not family:
                continue
            suffix = field.name[0].upper() + field.name[1:]
            symbol = "btrcShim" + suffix
            aliases.append(f"#define {symbol} btrcShimBuiltin{suffix}")
            args = [f"p{i}" for i in range(len(fn.param_types))]
            params = (
                ", ".join(
                    f"{t} {arg}" for t, arg in zip(fn.param_types, args, strict=True)
                )
                or "void"
            )
            prefix = "V(" if str(fn.return_type) == "void" else f"F({fn.return_type}, "
            rows.append(
                f"{prefix}{symbol}, {field.name}, ({params}), ({', '.join(args)}))"
            )
        if rows:
            tag = family[1]
            key = re.sub(r"(?<!^)(?=[A-Z])", "_", tag).upper()
            label = tag[0].lower() + tag[1:]
            families.append(f'X({key}, {tag}, {members[record.name]}, "{label}")')
            lists.append(" \\\n\t".join([f"#define BTRC_SHIM_{key}(F, V)", *rows]))
    if not public:
        external.update(names)
        module.function_pointer_typedefs = [
            item for item in module.function_pointer_typedefs if item.name not in names
        ]
    lists.append(" \\\n\t".join(["#define BTRC_SHIM_FAMILIES(X)", *families]))
    return names, "\n".join(aliases), "\n\n".join(lists)


def _native_record(header: str, name: str) -> str:
    """Project a flat ABI record into the provider's restricted grammar."""
    record = re.search(rf"(struct {name} \{{[^{{}}]*\}})(?: {name})?;", header)
    if not record:
        raise GeneratedSourceError(f"missing native ABI record {name}")
    # The provider grammar declares one field per statement.
    return (
        re.sub(
            r"^([ \t]*)(char|int|double) ([^;\n]+);$",
            lambda m: (
                m[1] + " ".join(f"{m[2]} {field.strip()};" for field in m[3].split(","))
            ),
            record[1],
            flags=re.MULTILINE,
        )
        + ";"
    )


def _menu_types(native: Path) -> str:
    """All toolkits borrow the same rows, including the capacity and platform fields."""
    header = (native / "Shim/Menu.h").read_text(encoding="utf-8")
    kinds = re.search(r"enum \{\s*BTRC_MENU_ACTION[^{}]*\};", header)
    if not kinds:
        raise GeneratedSourceError("missing menu item kinds")
    return "\n".join(
        (
            kinds[0],
            _native_record(header, "BtrcShimMenuItem"),
            _native_record(header, "BtrcShimMenu"),
            "",
        )
    )


def _accessible_types(root: Path) -> tuple[str, set[str]]:
    native = root / "src/stdlib/UI/Native/Shim"
    header = (native / "ShimAccessibility.h").read_text(encoding="utf-8")
    records = ("BtrcShimAccessible", "BtrcShimAccessibleView", "BtrcShimExposed")
    lines = ["struct BtrcShimWindow;"]
    for suffix in ("Role", "Action", "State"):
        body = re.search(rf"enum BtrcShimAccessible{suffix} (\{{[^{{}}]*\}});", header)
        if not body:
            raise GeneratedSourceError(f"missing accessible {suffix} enumeration")
        lines.append("enum " + body[1] + ";")
    for name in records:
        lines.append(
            re.sub(
                r"(?<!struct )\b(BtrcShim\w+)\b(?=\*)",
                r"struct \1",
                _native_record(header, name),
            )
        )
    return "\n".join(lines) + "\n", {"BtrcShimWindow", *records}


def _shim_constants(native: Path, implementation: str, *, views: bool = False) -> str:
    """Import whole enum groups so implicit values stay tied to the toolkit ABI."""
    header = (native / "Shim/Shim.h").read_text(encoding="utf-8")
    if views:
        header += (native / "Shim/ShimViews.h").read_text(encoding="utf-8")
    used = set(re.findall(r"\bBTRC_SHIM_\w+", implementation))
    groups = []
    for body in re.findall(r"enum BtrcShim\w+ (\{[^{}]*\});", header):
        if used.intersection(re.findall(r"\bBTRC_SHIM_\w+", body)):
            body = re.sub(r"= '(.)'", lambda m: f"= {ord(m[1])}", body)
            groups.append("enum " + body + ";\n")
    return "".join(groups)


def _winrt_constants(folder: Path) -> str:
    header = (folder / "XamlInterfaces.h").read_text(encoding="utf-8")
    interfaces = [f"BTRC_RT_{n}" for n in re.findall(r"^\s*I\((\w+),", header, re.M)]
    methods = [
        f"BTRC_RT_M_{n}_{m}"
        for n, m in re.findall(r"^\s*M\((\w+),\s*(\w+)\)", header, re.M)
    ]
    return (
        "enum {" + ", ".join([*interfaces, "BTRC_RT_INTERFACE_COUNT"]) + "};\n"
        "enum {"
        + ", ".join([*methods, "BTRC_RT_METHOD_COUNT"])
        + "};\n"
        + re.findall(r"enum \{[^{}]*\};", header)[-1]
        + "\n"
    )


def _vulkan_types(folder: Path, implementation: str) -> tuple[str, set[str]]:
    header = (folder / "khronos/vulkan_core.h").read_text(encoding="utf-8")
    used = set(re.findall(r"\bVK_[A-Z0-9_]+\b", implementation))
    constants = [
        f"{name} = {value}"
        for name, value in re.findall(
            r"^\s*(VK_\w+)\s*=\s*(-?(?:0x[\da-fA-F]+|\d+)),", header, re.M
        )
        if name in used
    ]
    lines = ["enum { " + ", ".join(constants) + " };"] if constants else []
    records = (
        "VkAttachmentDescription",
        "VkAttachmentReference",
        "VkVertexInputBindingDescription",
        "VkVertexInputAttributeDescription",
        "VkStencilOpState",
        "VkPipelineColorBlendAttachmentState",
        "VkDrmFormatModifierPropertiesEXT",
        "VkSpecializationMapEntry",
        "VkSurfaceFormatKHR",
        "VkExtensionProperties",
    )
    for name in records:
        # Only fields with scalar flag or enumeration types are projected.
        record = _native_record(header, name)
        if name == "VkExtensionProperties":
            width = re.search(r"^#define VK_MAX_EXTENSION_NAME_SIZE\s+(\d+)", header, re.M)
            if not width:
                raise GeneratedSourceError("missing Vulkan extension name bound")
            record = record.replace("VK_MAX_EXTENSION_NAME_SIZE", width[1])
        lines.append(re.sub(r"(?m)^(\s*)Vk\w+\s+", r"\1uint32_t ", record))
    return "\n".join(lines) + "\n", set(records)


def _telemetry_declarations(folder: Path, implementation: str) -> tuple[str, set[str]]:
    metrics = (folder / "ShimTelemetry.btrc").read_text(encoding="utf-8")
    buffer = (folder / "JsonBuffer.btrc").read_text(encoding="utf-8")
    records = re.findall(r"^struct Btrc\w+ \{[^{}]*\};", buffer + "\n" + metrics, re.M)
    names = set(re.findall(r"\b(btrcShim\w+)\s*\(", implementation))
    prototypes = {
        name: signature + ";"
        for signature, name in re.findall(
            r"^(@noThrow\s+[^;{(]+?\b(btrcShim\w+)\([^;{}]*?\))\s*\{", metrics, re.M
        )
        if name in names
    }
    return "\n".join([*records, *prototypes.values(), ""]), {
        r.split()[1] for r in records
    }


_WAYLAND_TYPES = {
    "WindowPolicy": "WindowTypes",
    "InputPolicy": "InputTypes",
    "CursorPolicy": "InputTypes",
    "ClipboardPolicy": "InputTypes",
    "ScenePolicy": "SceneTypes",
    "WirePolicy": "WireTypes",
    "GPUConnectionPolicy": "WireTypes",
    "PlatformPolicy": "PlatformTypes",
    **{
        name + "Policy": "SharedFrameTypes"
        for name in ("SharedFrame", "SharedFrameCapture", "SharedFrameGles")
    },
    **{
        name + "Policy": "InputTypes"
        for name in ("TextInput", "TouchInput", "DrawnAccessibility", "WaylandSurface")
    },
    **{
        name + "Policy": "WaylandTextTypes"
        for name in (
            "ControlText",
            "Label",
            "EditBuffer",
            "UnicodeBridge",
            "WaylandCanvas",
        )
    },
    **{
        name + "Policy": "ControlTypes"
        for name in (
            "Button",
            "Select",
            "Menus",
            "TextField",
            "TextLines",
            "Alert",
            "Tooltip",
        )
    },
}


def _external_records(types: str) -> set[str]:
    return set(re.findall(r"^struct (\w+)[ ;]", types, re.MULTILINE))


# Share the public, SDK-free ABI records. Only the provider that owns a
# handle defines its layout. Other providers see a forward declaration.
_WINDOWS_ABI = {
    "WindowsBootstrapPolicy", "WindowsLaunchAbi", "WindowsLaunchPolicy",
    "WindowsStoragePolicy", "WindowsUnavailable",
}


def _windows_abi_records(folder: Path, stem: str) -> str:
    header = (folder / "windows_os.h").read_text(encoding="utf-8")
    records = []
    for name in ("launch_options_t", "launch_error_t", "launch_result_t", "daemon_directory_entry"):
        record = re.search(rf"typedef struct \{{([^{{}}]+)\}} __btrc_windows_{name};", header)
        if not record:
            raise GeneratedSourceError(f"missing Windows ABI record {name}")
        fields = record[1].replace("uint32_t present, kind;", "uint32_t present; uint32_t kind;")
        records.append(f"struct windows_{name} {{{fields}}};")
    for handle in (
        "windows_launch_owner_t", "windows_supervisor_owner",
        "windows_daemon_file_owner", "host_daemon_init", "host_wos_bootstrap_pipe",
        "host_wos_startup_snapshot", "host_wos_transfer",
    ):
        if (stem, handle) in {
            ("WindowsStoragePolicy", "windows_daemon_file_owner"),
            ("WindowsLaunchPolicy", "host_wos_transfer"),
            ("WindowsLaunchPolicy", "windows_supervisor_owner"),
            ("WindowsBootstrapPolicy", "windows_supervisor_owner"),
            ("WindowsBootstrapPolicy", "host_wos_startup_snapshot"),
        }:
            continue  # The provider imports or defines the complete record.
        records.append(f"struct {handle};")
    return "\n".join(records) + "\n"


def _translation_unit(root: Path, path: str) -> tuple[str, set[str]]:
    """Read the same restricted translation unit for both compiler stages."""
    implementation = (root / path).read_text(encoding="utf-8")
    source = root / path
    folder, stem = source.parent, source.stem
    native = root / "src/stdlib/UI/Native"
    if stem in _WINDOWS_ABI or stem == "Win32ProcessPolicy":
        types = (
            (folder / "WindowsPolicy.btrc")
            .read_text(encoding="utf-8")
            .partition("@noThrow")[0]
        )
        if stem in {"WindowsBootstrapPolicy", "WindowsLaunchPolicy"}:
            protocol = (folder / "WindowsDaemonProtocol.btrc").read_text(encoding="utf-8")
            types += protocol.partition("@noThrow")[0]
        if stem in _WINDOWS_ABI:
            types += _windows_abi_records(folder, stem)
        if stem == "WindowsBootstrapPolicy":
            launch = (folder / "WindowsLaunchPolicy.btrc").read_text(encoding="utf-8")
            types += launch.partition("@noThrow")[0]
        return types + implementation, _external_records(types)
    if stem == "MenuPolicy":
        types = _menu_types(native)
        return types + implementation, _external_records(types)
    if stem == "ShimDispatchPolicy":
        types = (
            (folder / "ShimToolkitTypes.btrc")
            .read_text(encoding="utf-8")
            .partition("@noThrow")[0]
        )
        return types + implementation, _external_records(types)
    if stem == "WorkerThreadsPolicy":
        common = folder.parent / "Native/WorkerThreadsCommon.btrc"
        return common.read_text(encoding="utf-8") + "\n" + implementation, set()
    if stem in {"DetachedPosixPolicy", "DetachedWindowsPolicy"}:
        common = (folder / "DetachedSpawnPolicy.btrc").read_text(encoding="utf-8")
        types = common.partition("@noThrow")[0]
        return types + implementation, _external_records(types)
    if stem in {
        "FSHostPolicy",
        "FSKitHostPolicy",
        "FSKitVolumePolicy",
        "ProjectedFSPolicy",
    }:
        types = (root / "src/stdlib/System/FUSE/Native/FSABI.btrc").read_text(
            encoding="utf-8"
        )
        if stem == "ProjectedFSPolicy":
            types += "\n" + (folder / "ProjectedFSABI.btrc").read_text(encoding="utf-8")
        return types + "\n" + implementation, _external_records(types)
    if stem in {
        "GameControllerPolicy",
        "GamepadsPolicy",
        "XInputPolicy",
        "WebGamepadPolicy",
        "GamepadSlotsPolicy",
    }:
        slots = folder.parent / "Native"
        header = (slots / "Slots.h").read_text(encoding="utf-8")
        count = re.search(r"^#define BTRC_GAMEPAD_AXES (\d+)", header, re.M)
        if not count:
            raise GeneratedSourceError("missing gamepad axis count")
        record = _native_record(
            header.replace("typedef struct {", "typedef struct BtrcGamepadSlot {"),
            "BtrcGamepadSlot",
        )
        shared = (slots / "PadControls.btrc").read_text(encoding="utf-8")
        if stem != "GamepadSlotsPolicy":
            polling = stem in {"XInputPolicy", "WebGamepadPolicy"}
            shared += "\n" + (
                slots / ("PadPolling.btrc" if polling else "GamepadPolicy.btrc")
            ).read_text(encoding="utf-8")
        return "\n".join(
            [record.replace("BTRC_GAMEPAD_AXES", count[1]), shared, implementation]
        ), {"BtrcGamepadSlot"}
    if stem == "ImageDecodePolicy":
        header = (folder / "ImageDecode.h").read_text(encoding="utf-8")
        names = ("BtrcImageInfo", "BtrcImageDecodeOptions", "BtrcDecodedImage")
        groups = [
            "enum " + g + ";"
            for g in re.findall(
                r"typedef enum BtrcImage(?:Format|DecodeStatus) (\{[^{}]*\})", header
            )
        ]
        records = [
            re.sub(
                r"\bBtrcImage(?:Format|DecodeStatus)\b",
                "int",
                _native_record(header, n),
            )
            for n in names
        ]
        return "\n".join([*groups, *records, implementation]), set(names)
    if stem in {"WinPathPolicy", "WindowsFilesystemPolicy"}:
        common = root / "src/runtime/windows-win32/PathText.btrc"
        return common.read_text(encoding="utf-8") + "\n" + implementation, set()
    if stem in _WINDOWS_PATTERNS:
        header = (folder / "btrc_win_match_bytes.h").read_text(encoding="utf-8")
        body = re.search(r"enum btrc_win_list_error (\{[^{}]*\});", header)
        if not body:
            raise GeneratedSourceError("missing byte set diagnostic codes")
        types = (
            "struct btrc_win_byte_set { unsigned char bits[32]; };\nenum "
            + body[1]
            + ";\n"
        )
        if stem == "RegexPolicy":
            types += "struct win_regmatch_t { int64_t rm_so; int64_t rm_eo; };\n"
        if overlay := _WINDOWS_PATTERNS[stem]:
            name, prefix = overlay
            header = (folder / name).read_text(encoding="utf-8")
            constants = [
                f"win_{n} = {v}"
                for n, v in re.findall(
                    rf"^#define ({prefix}_\w+)\s+(-?0x[\da-fA-F]+|-?\d+)", header, re.M
                )
            ]
            types += "enum {" + ", ".join(constants) + "};\n"
        return types.replace("btrc_win_", "win_") + implementation, {
            "win_byte_set",
            "win_regmatch_t",
        }
    if stem == "AssetResidencyPolicy":
        header = (folder / "AssetResidency.h").read_text(encoding="utf-8")
        names = (
            "BtrcAssetRequest",
            "BtrcAssetResult",
            "BtrcAssetBand",
            "BtrcAssetResidencySlot",
            "BtrcAssetResidencyQueue",
        )
        types = [
            f"enum {{ {n} = {v} }};"
            for n, v in re.findall(
                r"^#define (BTRC_ASSET_RESIDENCY_MAX_\w+) (\d+u?)", header, re.M
            )
        ]
        types += [
            "enum " + body + ";"
            for body in re.findall(r"enum BtrcAsset\w+ (\{[^{}]*\});", header)
        ]
        for name in names:
            fields = _native_record(header, name).replace("_Atomic ", "")
            types.append(
                re.sub(
                    r"(?<!struct )\b(BtrcAsset\w+)(?=\s+\*?\w+;)", r"struct \1", fields
                )
            )
        return "\n".join([*types, implementation]), set(names)
    if stem == "ShmRecordRingPolicy":
        common = (folder / "ShmRecordPolicy.btrc").read_text(encoding="utf-8")
        return common + "\n" + implementation, set()
    if stem in {
        "ShmRingPolicy",
        "WinShmRegionPolicy",
        "WebShmRegionPolicy",
        "ShmRegionPolicy",
    }:
        platform = folder if stem == "ShmRingPolicy" else folder.parent
        if stem != "ShmRingPolicy":
            names = (platform / "ShmName.btrc").read_text(encoding="utf-8")
            implementation = names + "\n" + implementation
        header = (platform / "ShmRingPlatform.h").read_text(encoding="utf-8")
        return _native_record(header, "BtrcShmMapping") + "\n" + implementation, {
            "BtrcShmMapping"
        }
    if folder == native / "Linux/Wayland" and stem in _WAYLAND_TYPES:
        types = (folder / (_WAYLAND_TYPES[stem] + ".btrc")).read_text(encoding="utf-8")
        if _WAYLAND_TYPES[stem] == "ControlTypes":
            types = _menu_types(native) + types
        if _WAYLAND_TYPES[stem] == "SharedFrameTypes":
            types = (
                (folder.parent / "DmaBufReceiverTypes.btrc").read_text(encoding="utf-8")
                + "\n"
                + types
            )
        if stem in {
            "ScenePolicy",
            "WindowPolicy",
            "InputPolicy",
            "CursorPolicy",
            "ClipboardPolicy",
        } or _WAYLAND_TYPES[stem] in {"ControlTypes", "InputTypes"}:
            types = _shim_constants(native, types + implementation) + types
        if stem == "DrawnAccessibilityPolicy":
            accessibility, _ = _accessible_types(root)
            types = accessibility.replace("struct BtrcShimWindow;", "") + types
        return types + "\n" + implementation, _external_records(types) - set(
            re.findall(r"^struct (\w+) \{", implementation, re.MULTILINE)
        )
    if source in {
        native / "Linux/DmaBufReceiverPolicy.btrc",
        native / "Toolkits/ToolkitFeed.btrc",
        native / "Toolkits/Qt/QtSharedFramePolicy.btrc",
    }:
        types = (native / "Linux/DmaBufReceiverTypes.btrc").read_text(encoding="utf-8")
        return types + "\n" + implementation, _external_records(types) - set(
            re.findall(r"^struct (\w+) \{", implementation, re.MULTILINE)
        )
    if stem == "ShimTelemetryLinux":
        types, external = _telemetry_declarations(native / "Shim", implementation)
        return types + implementation, external
    if source in {
        native / "Shim/ShimTelemetryHost.btrc",
        native / "MacOS/AppKitTelemetryPolicy.btrc",
    }:
        shim = native / "Shim"
        channel = (shim / "DriverChannel.btrc").read_text(encoding="utf-8")
        location = (shim / "TelemetryLocation.btrc").read_text(encoding="utf-8")
        implementation = "\n".join((channel, location, implementation))
        types, external = _telemetry_declarations(shim, implementation)
        return types + implementation, external
    if stem == "GtkWebPolicy":
        return _shim_constants(native, implementation) + implementation, set()
    if folder == native / "Toolkits/WinUI":
        types = _shim_constants(native, implementation) + _winrt_constants(folder)
        return types + implementation, {"BtrcXamlIsland"}
    if source in {
        native / "Windows/Win32ShimPolicy.btrc",
        native / "Windows/Win32ViewsPolicy.btrc",
        native / "Toolkits/GTK/GtkWindowPolicy.btrc",
        native / "Toolkits/Qt/QtWindowPolicy.btrc",
        native / "Shim/ShimInjectPolicy.btrc",
        native / "Toolkits/ToolkitWindow.btrc",
        native / "Android/AndroidShimPolicy.btrc",
        native / "Android/AndroidViewsPolicy.btrc",
        native / "Toolkits/GTK/GtkWidgetPolicy.btrc",
        native / "Toolkits/GTK/GtkMenusPolicy.btrc",
        native / "Toolkits/GTK/GtkExternalPolicy.btrc",
        native / "Windows/Win32TouchesPolicy.btrc",
        native / "Windows/Win32WebPolicy.btrc",
        native / "Windows/Win32MenusPolicy.btrc",
        native / "Windows/Win32SharedFramePolicy.btrc",
        native / "Windows/Win32ControlsPolicy.btrc",
        native / "IOS/UIKitShimPolicy.btrc",
        native / "IOS/UIKitControlsPolicy.btrc",
        native / "Toolkits/Qt/QtControlsPolicy.btrc",
        native / "Toolkits/Qt/QtViewsPolicy.btrc",
        native / "Toolkits/GTK/GtkViewsPolicy.btrc",
    }:
        header = (native / "Shim/Shim.h").read_text(encoding="utf-8")
        shared = {
            "GtkWidgetPolicy": "ToolkitControls",
            "QtControlsPolicy": "ToolkitControls",
            "GtkViewsPolicy": "ToolkitViews",
            "QtViewsPolicy": "ToolkitViews",
        }.get(stem)
        if shared:
            common = native / "Toolkits" / (shared + ".btrc")
            implementation = common.read_text(encoding="utf-8") + "\n" + implementation
        types = _shim_constants(
            native,
            implementation,
            views=shared == "ToolkitViews" or stem == "AndroidViewsPolicy",
        ) + _native_record(header, "BtrcShimEvent").replace(
            "enum BtrcShimPhysicalKeySet", "unsigned int"
        )
        external = {"BtrcShimEvent", "BtrcShimWindow"}
        if stem in {"AndroidShimPolicy", "AndroidViewsPolicy"}:
            implementation = (
                (folder / "AndroidTypes.btrc").read_text(encoding="utf-8")
                + "\n"
                + implementation
            )
            external.add("BtrcShimControl")
        if stem == "GtkWidgetPolicy":
            external.add("GdkRGBA")
        if shared or stem in {
            "GtkExternalPolicy",
            "Win32ViewsPolicy",
            "Win32WebPolicy",
        }:
            external.add("BtrcShimControl")
        if stem in {
            "Win32MenusPolicy",
            "GtkMenusPolicy",
            "AndroidShimPolicy",
            "AndroidViewsPolicy",
        }:
            types += _menu_types(native)
            external.update(("BtrcShimMenuItem", "BtrcShimMenu"))
        if stem == "Win32ShimPolicy":
            external.add("COMDLG_FILTERSPEC")
        if stem in {"ToolkitWindow", "ShimInjectPolicy"}:
            external.add("BtrcShimInjectEmitFn")
        if stem == "ShimInjectPolicy":
            keys = (native / "DriverKeys.h").read_text(encoding="utf-8")
            types += "\n" + _native_record(keys, "BtrcDriverKey")
            external.add("BtrcDriverKey")
        if stem == "QtViewsPolicy":
            external.add("ToolItem")
        if stem == "Win32ViewsPolicy":
            external.add("BtrcShimMenu")
        if stem in {"Win32ControlsPolicy", "Win32ViewsPolicy"}:
            host = (folder / "Win32ShimPrivate.h").read_text(encoding="utf-8")
            hole = _native_record(host, "BtrcWinHole").replace(
                "RECT area", "struct WinRect area"
            )
            placement = (
                _native_record(host, "BtrcWinPlacement")
                .replace("HWND ", "void* ")
                .replace("BtrcWinHole*", "struct BtrcWinHole*")
            )
            implementation = implementation.replace(
                "// Native placement records.", hole + "\n" + placement
            )
            external.update(("BtrcWinHole", "BtrcWinPlacement"))
        return types + "\n" + implementation, external
    if stem == "AndroidDrawnPolicy":
        prelude, external = _accessible_types(root)
        header = (native / "Shim/Shim.h").read_text(encoding="utf-8")
        event = _native_record(header, "BtrcShimEvent").replace(
            "enum BtrcShimPhysicalKeySet", "unsigned int"
        )
        return prelude + _shim_constants(
            native, implementation
        ) + event + "\n" + implementation, external | {"BtrcShimEvent"}
    if stem in {
        "GtkDrawingPolicy",
        "Win32Canvas2DPolicy",
        "Canvas2DQuartzPolicy",
        "Canvas2DListPolicy",
    }:
        header = (native / "Canvas2DList.h").read_text(encoding="utf-8")
        names = ("BtrcCanvasImage", "BtrcCanvasShape", "BtrcCanvasStop")
        groups = [
            "enum " + g + ";"
            for g in re.findall(
                r"enum (?:BtrcCanvasShapeKind )?(\{\s*BTRC_CANVAS_(?:RECT|MOVE)\b[^{}]*\})",
                header,
            )
        ]
        records = [
            _native_record(header, n).replace("BtrcCanvasShapeKind kind", "int kind")
            for n in names
        ]
        if stem == "Canvas2DQuartzPolicy":
            groups += re.findall(
                r"enum \{\s*BTRC_CANVAS_NUMBER_LIMIT\b[^{}]*\};", header
            )
        if stem in {"Canvas2DListPolicy", "Win32Canvas2DPolicy"}:
            groups += re.findall(
                r"enum \{\s*BTRC_CANVAS_(?:SAVE|NUMBER_LIMIT)\b[^{}]*\};", header
            )
            records.append(
                _native_record(header, "BtrcCanvasList").replace(
                    "BtrcCanvasImage images", "struct BtrcCanvasImage images"
                )
            )
            names += ("BtrcCanvasList", "BtrcCanvasPainter")
        if stem == "Win32Canvas2DPolicy":
            names += (
                "BtrcShimControl",
                "BtrcD2DColor",
                "BtrcD2DGradientStop",
                "BtrcD2DRect",
                "BtrcD2DMatrix",
            )
        return "\n".join([*groups, *records, implementation]), set(names)
    if source == native / "Web/WebDomCanvas2DPolicy.btrc":
        header = (native / "Canvas2DList.h").read_text(encoding="utf-8")
        limit = re.search(r"BTRC_CANVAS_IMAGE_LIMIT\s*=\s*(\d+)", header)
        if not limit:
            raise GeneratedSourceError("missing canvas image limit")
        image = _native_record(header, "BtrcCanvasImage")
        canvas = (
            _native_record(header, "BtrcCanvasList")
            .replace("BtrcCanvasImage images", "struct BtrcCanvasImage images")
            .replace("BTRC_CANVAS_IMAGE_LIMIT", limit[1])
        )
        return image + "\n" + canvas + "\n" + implementation, {
            "BtrcCanvasList",
            "BtrcCanvasImage",
        }
    if path in {
        "src/stdlib/Net/IPC/SessionPolicy.btrc",
        "src/stdlib/Net/IPC/SessionPlatformPolicy.btrc",
    }:
        header = (folder / "Session.h").read_text(encoding="utf-8")
        constants = re.findall(r"enum \{[^{}]*\};", header)
        for name, value in re.findall(r"^#define (BTRC_IPC_\w+) (\d+)$", header, re.M):
            constants.append(f"enum {{ {name} = {value} }};")
        return "\n".join([*constants, implementation]), {
            "BtrcIpcLock",
        }
    if path.startswith("src/stdlib/Media/Audio/") and stem in {
        "WASAPIPolicy",
        "AAudioPolicy",
        "RemoteIOPolicy",
        "WebAudioPolicy",
    }:
        audio = folder.parent / "Native"
        row = _native_record(
            (audio / "Device.h").read_text(encoding="utf-8"), "BtrcAudioDeviceRow"
        )
        duplex = (audio / "AudioDuplex.btrc").read_text(encoding="utf-8")
        return "\n".join([row, duplex, implementation]), {"BtrcAudioDeviceRow"}
    if path == "src/stdlib/Core/Text/Unicode/UnicodePolicy.btrc":
        # The conformance fixtures consume a single relocatable header.
        implementation = (root / "src/runtime/core/Utf8.btrc").read_text(
            encoding="utf-8"
        ) + implementation
    if path in {
        "src/stdlib/UI/Native/Web/WebDomPolicy.btrc",
        "src/stdlib/UI/Native/Web/WebElements.btrc",
        "src/stdlib/UI/Native/Web/WebDomViewsPolicy.btrc",
    }:
        native = (root / path).parent
        if stem in {"WebDomPolicy", "WebDomViewsPolicy"}:
            ids = (native / "WebDomIds.btrc").read_text(encoding="utf-8")
            constants = re.sub(r"^enum BtrcWebDom\w+ \{", "enum {", ids, flags=re.M)
            implementation = constants + implementation
        if stem == "WebDomViewsPolicy":
            return implementation, set()
        types = (native / "WebDomTypes.btrc").read_text(encoding="utf-8")
        if path.endswith("/WebDomPolicy.btrc"):
            telemetry, external = _telemetry_declarations(
                native.parent / "Shim", implementation
            )
            return types + telemetry + implementation, external
        # Use each EM_JS declaration as the source of its typed binding.
        browser = (native / "WebDom.c").read_text(encoding="utf-8")
        declarations = re.findall(
            r"^EM_JS\(void, (btrcJs\w+), \(([^)]*)\),", browser, re.MULTILINE
        )
        used = set(re.findall(r"\b(btrcJs\w+)\s*\(", implementation))
        bindings = [
            f"@noThrow void {name}({args});"
            for name, args in declarations
            if name in used
        ]
        external = set(re.findall(r"^struct (\w+) \{", types, re.MULTILINE))
        return types + "\n".join(bindings) + "\n" + implementation, external
    if path in {
        "src/stdlib/UI/Native/Shim/ShimAccessibilityPolicy.btrc",
        "src/stdlib/UI/Native/Windows/Win32AccessibilityPolicy.btrc",
        "src/stdlib/UI/Native/IOS/UIKitDrawnPolicy.btrc",
        "src/stdlib/UI/Native/Windows/UIAMappingPolicy.btrc",
        "src/stdlib/UI/Native/Web/WebAccessibilityPolicy.btrc",
    }:
        prelude, external = _accessible_types(root)
        if stem == "Win32AccessibilityPolicy":
            event = _native_record(
                (native / "Shim/Shim.h").read_text(encoding="utf-8"), "BtrcShimEvent"
            )
            prelude += (
                _shim_constants(native, implementation)
                + event.replace("enum BtrcShimPhysicalKeySet", "unsigned int")
                + "\n"
            )
            external.add("BtrcShimEvent")
        return prelude + implementation, external
    if stem == "MidiPolicy":
        header = (folder / "MidiCorePrivate.h").read_text(encoding="utf-8")
        return _native_record(header, "BtrcMidiRecord") + "\n" + implementation, {
            "BtrcMidiRecord"
        }
    if path in {
        "src/stdlib/Media/MIDI/Windows/WinMMPolicy.btrc",
        "src/stdlib/Media/MIDI/Web/WebMidiPolicy.btrc",
        "src/stdlib/Media/MIDI/Apple/CoreMidiPolicy.btrc",
        "src/stdlib/Media/MIDI/Android/AMidiPolicy.btrc",
        "src/stdlib/Media/MIDI/Linux/AlsaSequencerPolicy.btrc",
    }:
        native = root / "src/stdlib/Media/MIDI/Native"
        records = {"BtrcMidiDeviceRow": "Midi.h", "BtrcMidiRecord": "MidiCorePrivate.h"}
        prefix = []
        for name, filename in records.items():
            text = (native / filename).read_text(encoding="utf-8")
            prefix.append(_native_record(text, name))
        prefix.append((native / "MidiPortPolicy.btrc").read_text(encoding="utf-8"))
        if stem != "WebMidiPolicy":
            prefix.append((native / "MidiHostPolicy.btrc").read_text(encoding="utf-8"))
        external = set(records)
        if stem == "AlsaSequencerPolicy":
            external.update(("BtrcMidiInputStorage", "BtrcMidiOutputStorage"))
        return "\n".join((*prefix, implementation)), external
    if path == _DRIVER_TYPES:
        return _driver_types(root, public=True)
    if path not in {
        _DRIVER,
        _DRIVER_DIAGNOSTICS,
        "src/stdlib/GPU/Vulkan/VulkanPolicy.btrc",
        "src/stdlib/GPU/Vulkan/VulkanDevicePolicy.btrc",
        "src/stdlib/GPU/Vulkan/VulkanBatchPolicy.btrc",
        "src/stdlib/GPU/Vulkan/VulkanSurfacePolicy.btrc",
        "src/stdlib/GPU/Cuda/CudaPolicy.btrc",
        "src/stdlib/GPU/Cuda/CollectivePolicy.btrc",
        "src/stdlib/GPU/Metal/MetalPolicy.btrc",
        "src/stdlib/GPU/D3D12/D3D12Policy.btrc",
        "src/stdlib/GPU/Web/WebGPUPolicy.btrc",
        "src/stdlib/GPU/Web/WebCanvasPolicy.btrc",
    }:
        return implementation, set()
    prelude, external = _driver_types(root, implementation=implementation)
    if path == _DRIVER_DIAGNOSTICS:
        # The freestanding and GPU formatters share the same bounded sink.
        bootstrap = (root / "src/runtime/core/Bootstrap.btrc").read_text(encoding="utf-8")
        prelude += "@noThrow void* memset(void* dest, int value, size_t count);\n"
        prelude += bootstrap[bootstrap.index("struct BtrcFormatSink {"):] + "\n"
    elif path == _DRIVER or stem in {
        "CudaPolicy", "CollectivePolicy", "D3D12Policy", "MetalPolicy",
        "VulkanBatchPolicy", "VulkanDevicePolicy", "VulkanPolicy", "WebGPUPolicy",
    }:
        # Check each caller against the same btrc signatures. Only the
        # diagnostics header emits the implementation and argument layout.
        diagnostics = (root / _DRIVER_DIAGNOSTICS).read_text(encoding="utf-8")
        records = diagnostics.partition("@noThrow")[0]
        external.update(_external_records(records))
        signatures = re.findall(r"^@noThrow [^;{}]+?\)", diagnostics, re.MULTILINE)
        prelude += records + "".join(f"{signature};\n" for signature in signatures)
    if stem == "CudaPolicy":
        header = (folder / "CudaBackend.h").read_text(encoding="utf-8")
        prelude += _native_record(header, "BtrcGpuCudaStatistics") + "\n"
        external.add("BtrcGpuCudaStatistics")
        api = (folder / "CudaApi.h").read_text(encoding="utf-8")
        for tag in ("CUresult", "cublasStatus_t", "cublasOperation_t", "cudaDataType"):
            constants = re.search(
                rf"typedef enum {tag}\s*(\{{[^{{}}]*\}})\s*{tag};", api
            )
            if not constants:
                raise GeneratedSourceError(f"missing CUDA ABI enumeration {tag}")
            prelude += "enum " + constants[1] + ";\n"
    if stem in {
        "VulkanPolicy",
        "VulkanBatchPolicy",
        "VulkanSurfacePolicy",
        "VulkanDevicePolicy",
    }:
        vk, records = _vulkan_types(folder, implementation)
        prelude += vk
        external.update(records)
        if stem != "VulkanSurfacePolicy":
            shared = (folder / "VulkanTypes.btrc").read_text(encoding="utf-8")
            if stem == "VulkanPolicy":
                implementation = shared + "\n" + implementation
            else:
                external.update(_external_records(shared))
                prelude += shared + "\n"
        if stem in {"VulkanBatchPolicy", "VulkanDevicePolicy"}:
            projection = (
                folder / (stem.removesuffix("Policy") + "Types.btrc")
            ).read_text(encoding="utf-8")
            external.update(_external_records(projection))
            prelude += projection + "\n"
    # A backend may define the private layout of an opaque handle. Keep its
    # forward declaration and definition together when emitting that provider.
    opaque = set(re.findall(r"^struct (BtrcGpu\w+);$", prelude, re.MULTILINE))
    defined = set(
        re.findall(r"^struct (BtrcGpu\w+)\s*\{", implementation, re.MULTILINE)
    )
    external -= opaque & defined
    return prelude + implementation, external


def native_provider_source(
    root: Path, path: str
) -> tuple[str, tuple[str, ...], set[str]]:
    """Only explicit, bodyless declarations in a listed provider can cross the host boundary.

    Parse the fully composed source, including shared interfaces. Both stages
    use this exact list when checking imported calls in the lowered program.
    """
    from src.compiler.python.lexer.lexer import Lexer
    from src.compiler.python.parser.parser import Parser
    from src.compiler.python.syntax.ast.generated import FunctionDecl

    text, external = _translation_unit(root, path)
    lexer = Lexer(text, path)
    declarations = Parser(lexer.tokenize(), lexer.doc_comments).parse().declarations
    defined = {
        d.name
        for d in declarations
        if isinstance(d, FunctionDecl) and d.body is not None
    }
    imports = tuple(
        d.name
        for d in declarations
        if isinstance(d, FunctionDecl) and d.body is None and d.name not in defined
    )
    return text, imports, external


# Only definitions in these host namespaces have external linkage.
_PUBLIC_ENTRY_POINTS: dict[str, str | tuple[str, ...]] = {
    "WindowsBootstrapPolicy": ("windows_supervisor_", "host_wos_bootstrap_", "host_wos_startup_snapshot_"),
    "WindowsLaunchAbi": ("windows_", "host_wos_bootstrap_invocation"),
    "WindowsUnavailable": ("windows_", "host_wos_"),
    "WindowsLaunchPolicy": ("windows_launch", "windows_supervisor_", "host_wos_transfer_"),
    "WindowsStoragePolicy": "windows_daemon_",
    "ShimAccessibilityPolicy": "btrcShim",
    "ShimTelemetryHost": (
        "btrcShimTelemetry",
        "btrcShimDriver",
        "btrcShimDrainPosted",
        "btrcShimPost",
        "btrcShimPendingPostedCount",
        "btrcShimUiDestroyDispatch",
    ),
    "CollectivePolicy": "btrcCudaCollective",
    "ColumnTablePolicy": "btrcColumnTable",
    "FileTransferPolicy": "btrcFile",
    "DirectoryEnumeratorPolicy": "btrcDirEnum",
    "SessionPolicy": "btrcIpc",
    "PowerLifecyclePolicy": "btrc",
    "ShmRingPolicy": "btrcShmRing",
    "ShmRecordRingPolicy": "btrcShmRecordRing",
    "SessionPlatformPolicy": "btrcIpc",
    "WinUIControlsPolicy": "btrcXaml",
    "Win32ControlsPolicy": (
        "btrcShim",
        "btrcWinPlacement",
        "btrcWinControlId",
        "btrcWinControlWindow",
        "btrcWinControlExtension",
        "btrcWinControlPushText",
        "btrcWinControlPushEvent",
    ),
    "Win32ShimPolicy": "btrcShim",
    "Win32ViewsPolicy": "btrcShim",
    "Win32WebPolicy": "btrcShimWeb",
    "Win32ClipboardPolicy": "btrcClipboard",
    "Win32AccessibilityPolicy": "btrcShim",
    "GtkViewsPolicy": "btrcShim",
    "GtkWindowPolicy": "btrcShim",
    "JSSESocketPolicy": "btrcJSSE",
    "DmaBufReceiverPolicy": "btrcDmaBuf",
    "Win32Canvas2DPolicy": "btrcShim",
    "ToolkitWindow": "btrcShim",
    "Win32TrayPolicy": "btrcWin32",
    "Win32SocketsPolicy": "btrcWinSocket",
    "WinRTPolicy": "btrcRt",
    "MenuPolicy": "btrcShimMenu",
    "ShimDispatchPolicy": "btrcShim",
    "WebElements": "btrcWebDom",
    "WebDomPolicy": ("btrcWebDom", "btrcWebTelemetry", "btrcWebDriver", "btrcWebUi"),
    "ExecutableMemoryPolicy": "btrcExecMem",
    "ShmRegionPolicy": "btrcShmPlatform",
    "WinShmRegionPolicy": "btrcShmPlatform",
    "WebShmRegionPolicy": "btrcShmPlatform",
    "WebDomFramePolicy": "btrcWebDom",
    "WebDomCanvas2DPolicy": "btrcWebDom",
    "WebDomViewsPolicy": "btrcWebDom",
    "WebAccessibilityPolicy": "btrcWeb",
    "WirePolicy": "btrcWayland",
    "GPUConnectionPolicy": "btrcWayland",
    "SharedFrameGlesPolicy": "btrcLinux",
    "WebAudioPolicy": "btrcWebAudio",
    "AudioManagerPolicy": ("btrcAAudio", "btrcAudioAndroidCanRecord"),
    "PlatformPolicy": "btrcShim",
    "WindowPolicy": "btrcWayland",
    "InputPolicy": "btrcWayland",
    "CursorPolicy": "btrcWayland",
    "ClipboardPolicy": "btrc",
    "SharedGLPolicy": "btrcSharedGL",
    "FSHostPolicy": "btrcFS",
    "ProjectedFSPolicy": "btrcFS",
    "AppKitTelemetryPolicy": "btrcTelemetry",
    "GtkWidgetPolicy": "btrc",
    "QtControlsPolicy": "btrcShim",
    "AndroidShimPolicy": ("btrcShim", "btrcAndroid"),
    "AndroidViewsPolicy": ("btrcShim", "btrcAndroid"),
    "GtkMenusPolicy": "btrc",
    "RealtimeKitPolicy": "btrcRealtimeKit",
    "WorkerPoolPolicy": "btrcRealtime",
    "WorkerThreadsPolicy": "btrcRealtime",
    "AlsaSequencerPolicy": "btrcPlatformMidi",
    "GamepadSlotsPolicy": "btrcGamepad",
    "XInputPolicy": "btrcGamepad",
    "WebGamepadPolicy": "btrcGamepad",
    "EvdevPolicy": "btrcEvdev",
    "DetachedSpawnPolicy": "btrcDetachedSpawn",
    "PersistentStorePolicy": "btrcWebStore",
    "ScenePolicy": "btrc",
    **{
        stem: "btrc"
        for stem, types in _WAYLAND_TYPES.items()
        if types in {"ControlTypes", "WaylandTextTypes"}
    },
    **{
        name + "Policy": "btrc"
        for name in ("TextInput", "TouchInput", "DrawnAccessibility", "WaylandSurface")
    },
}


def _driver_exports(
    module: IRModule, callbacks: dict[str, str]
) -> list[IRFunctionDecl]:
    """Project the checked front definitions. Backend interop has a separate private ABI."""
    from dataclasses import replace
    from src.compiler.python.ir.nodes import CType, IRFunctionDecl

    declarations = []
    for fn in module.function_defs:
        if fn.is_static or not fn.name.startswith("btrc_gpu_"):
            continue
        if fn.name.startswith("btrc_gpu_backend_") or fn.name.endswith("_adopt"):
            continue
        params = [
            replace(arg, c_type=CType(callbacks[str(arg.c_type)]))
            if str(arg.c_type) in callbacks
            else arg
            for arg in fn.params
        ]
        declarations.append(
            IRFunctionDecl(name=fn.name, return_type=fn.return_type, params=params)
        )
    return declarations


def native_provider(
    root: Path, path: str, *, driver_api: list[IRFunctionDecl] | None = None
) -> GeneratedArtifact:
    """Compile a private provider into the translation unit that supplies its host ABI."""
    from src.compiler.python.backend.c_emitter import CEmitter
    from .runtime import _compile_provider

    source = PurePosixPath(path)
    text, imports, external = native_provider_source(root, path)
    module = _compile_provider(text, path, imports)
    # One platform adapter can include several private providers. Span
    # layouts share the compiler's structural guards. Local operations
    # need private names because each header emits its own definitions.
    from src.compiler.python.ir.nodes import IRCall

    driver = path == _DRIVER
    public = _PUBLIC_ENTRY_POINTS.get(source.stem)
    prefix = ""
    if path == "src/stdlib/UI/Native/Linux/Wayland/SharedFramePolicy.btrc":
        public = "btrcLinux"
    if driver:
        public, prefix = "gpu_", "btrc_"
    elif source.stem == "CudaPolicy":
        public, prefix = "gpu_cuda_", "btrc_"
    # Two providers in one translation unit may prove the same payload.
    # The assertion names have no users outside their enum declarations.
    for proof in module.enum_defs:
        if proof.atomic_payload:
            for entry in proof.values:
                entry.name = source.stem + "_" + entry.name
    private = {
        fn.name: source.stem + "_" + fn.name
        for fn in module.function_defs
        if fn.name.startswith("__btrc_span_")
    }
    if prefix or private:
        for fn in module.function_defs:
            for node in fn.body.walk():
                if not isinstance(node, IRCall) or not isinstance(node.callee, str):
                    continue
                if node.callee in private:
                    node.callee = private[node.callee]
                elif prefix and public and node.callee.startswith(public):
                    node.callee = prefix + node.callee
    if source.stem == "WebDomIds":
        # Only enum declarations belong in the public header.
        module.function_decls.clear()
        module.function_defs.clear()
        _export_enum_members(module)
    public_types = path == _DRIVER_TYPES
    abi_names = {}
    if public_types or "BtrcGpuDriver" in external:
        abi_names = _driver_abi_names(module, public=public_types, external=external)
    toolkit_types = source.stem == "ShimToolkitTypes"
    if toolkit_types or source.stem == "ShimDispatchPolicy":
        abi_names, aliases, lists = _toolkit_abi(
            module, public=toolkit_types, external=external
        )
    if external or source.stem in {"GtkWebPolicy", "WebDomViewsPolicy"} or public_types:
        # These records and constants already have definitions in the host headers.
        # Only the prefix is imported. Backends can still define private enums.
        imported = {
            id(item)
            for item in module.enum_defs
            if item.values
            and (
                item.values[0].name.startswith(
                    (
                        "BTRC_GPU_",
                        "BTRC_FS_",
                        "BTRC_WOS_",
                        "BTRC_DAEMON_",
                        "DETACHED_",
                        "BTRC_ASSET_",
                        "REG_",
                        "win_list_",
                        "BTRC_IMAGE_",
                        "BTRC_CANVAS_",
                        "BTRC_WEB_DOM_",
                        "BTRC_SHIM_",
                        "BTRC_IPC_",
                        "VK_",
                        "AAUDIO_",
                        "AUDCLNT_",
                        "WAVE_FORMAT_",
                        "SPEAKER_",
                        "CUDA_SUCCESS",
                        "CUBLAS_STATUS_SUCCESS",
                        "CUBLAS_OP_",
                        "CUDA_R_",
                        "BTRC_RT_",
                        "BTRC_XAML_",
                        "BTRC_TEXT_",
                        "BTRC_MENU_",
                        "KEY_PAGEUP",
                        "BTRC_GRAPHEME_",
                        "BTRC_LINE_BREAK_",
                    )
                )
                or (
                    source.stem == "WindowsBootstrapPolicy"
                    and item.values[0].name in {"WL_INPUT", "WL_SAVED_OUT"}
                )
                or (
                    path.endswith("/WebElements.btrc")
                    and item.values[0].name.startswith("WEB_")
                )
            )
            and not item.name
        }
        module.enum_defs = [
            item
            for item in module.enum_defs
            if id(item) not in imported and item.name not in external
        ]
        module.struct_forwards = [
            item for item in module.struct_forwards if item.name not in external
        ]
        module.struct_defs = [
            item for item in module.struct_defs if item.name not in external
        ]
        module.record_type_declaration_plan(
            [
                item
                for item in module.ordered_type_declarations
                if id(item) not in imported and item.name not in external
            ]
        )
    # A host build exercises the same element state without a live DOM.
    # Consume each argument once so side effects and warning flags agree.
    browser_sinks: dict[str, str] = {}
    if source.stem in {
        "WebElements",
        "WebDomPolicy",
        "WebDomViewsPolicy",
        "WebDomFramePolicy",
        "WebDomCanvas2DPolicy",
    }:
        for fn in module.function_decls:
            # btrcJson* helpers run on the host as well as in Wasm.
            if fn.name not in imports or not re.match(r"btrcJs[A-Z]", fn.name) or str(fn.return_type) != "void":
                continue
            args = [f"a{i}" for i in range(len(fn.params))]
            consume = ", ".join(f"(void)({arg})" for arg in args) or "(void)0"
            browser_sinks[fn.name] = f"#define {fn.name}({', '.join(args)}) ({consume})"

    # Private driver adapters are defined after the generated records.
    # Their checked btrc declarations are the one prototype list.
    host_prefixes = {
        "WindowsLaunchPolicy": (
            "launchNative", "launchEnvironment", "launchNullStream", "launchExitCode",
            "launchPackEnvironment", "launchFileHandle", "launchJob", "launchImage",
            "launchReadImage", "launchSerial", "launchPipe", "launchPrivateFd",
            "launchFlush", "launchSyncStdio", "launchDuplicateHandle", "launchOpenLog",
            "launchListHandles", "launchCreate", "transfer", "bootstrapStandard",
            "bootstrapClientPid", "bootstrapWipe",
        ),
        "WindowsBootstrapPolicy": (
            "bootstrapPost", "bootstrapPoll", "bootstrapWait", "bootstrapCancel",
            "bootstrapEventSlot", "bootstrapEndpointBytes", "bootstrapInherited",
            "bootstrapCharacter", "bootstrapUninherit", "bootstrapPipe",
            "bootstrapServer", "bootstrapClient", "bootstrapEnvironment", "bootstrapUtf8",
        ),
        "WindowsStoragePolicy": ("storageNative", "storageSurrogate"),
        "MetalPolicy": "btrcMetal",
        "CudaPolicy": (
            "cudaState", "cudaLimits", "cudaNewDevice", "cudaDeleteDevice",
            "cudaDriverLibraries", "cudaEnsureBlasLibrary", "cudaSgemm", "cudaGemm",
        ),
        "AlsaSequencerPolicy": ("alsa", "createPort"),
        "WinMMPolicy": "win",
        "ClientResolverPolicy": "resolver",
        "JSSESocketPolicy": "jsse",
        "Win32TrayPolicy": "tray",
        "AppKitTelemetryPolicy": ("driver", "telNative"),
        "Win32ShimPolicy": "win",
        "Win32ControlsPolicy": "win",
        "Win32ViewsPolicy": "win",
        "Win32SharedFramePolicy": "winFrame",
        "WorkerThreadsPolicy": ("aw", "px", "wt"),
        "Win32SocketsPolicy": "ws",
        "AndroidShimPolicy": "android",
        "AndroidViewsPolicy": "android",
        "DmaBufReceiverPolicy": ("dmaReadMessage", "dmaDevice"),
        "Win32Canvas2DPolicy": "win",
        "ShimTelemetryLinux": ("telLinux",),
        "ShimTelemetryHost": (
            "telemetry",
            "driver",
            "btrcShimNowNs",
            "btrcShimPid",
            "btrcShimTelCapture",
            "btrcShimTelQuery",
            "btrcShimFormatPc",
        ),
        "DirectoryEnumeratorPolicy": "dir",
        "DetachedSpawnPolicy": "detached",
        "DetachedPosixPolicy": "detached",
        "DetachedWindowsPolicy": "detached",
        "TrashPolicy": "trash",
        "ColumnTablePolicy": "table",
        "FileTransferPolicy": "transfer",
    }

    def declare_host(name: str) -> bool:
        if source.stem == "WindowsBootstrapPolicy" and name == "bootstrapClientPid":
            return False  # Already declared by the launch provider in this translation unit.
        if source.stem == "CudaPolicy" and name in {"cudaLock", "cudaUnlock"}:
            return True
        if source.stem == "D3D12Policy" and name.startswith("bdx_"):
            # The loader and cache aliases precede the policy. The two enum
            # adapters retain the exact Windows or driver ABI in the host.
            return not name.startswith("bdx_cache_") and name not in {
                "bdx_env_enabled", "bdx_ready", "bdx_is_window", "bdx_load_error",
                "bdx_hash", "bdx_read_mask", "bdx_shader_read", "bdx_unordered",
                "bdx_lost", "bdx_transition",
            }
        if source.stem in host_prefixes and name.startswith(host_prefixes[source.stem]):
            return True
        return path == _DRIVER and name.startswith("front_")

    module.function_decls = [
        fn
        for fn in module.function_decls
        if fn.name not in imports or declare_host(fn.name)
    ]
    # Public entry points retain their platform ABI. Keep helpers private
    # even when several providers share the same native translation unit.
    for fn in [*module.function_decls, *module.function_defs]:
        fn.is_static = True
        if fn.name in private:
            fn.name = private[fn.name]
            continue
        if source.stem == "WebDomPolicy" and fn.name in {
            "btrcWebDomNodeLookup",
            "btrcWebDomCopyString",
            "btrcWebDomCursorCss",
            "btrcWebDomClampByte",
            "btrcWebDriverKeyCodeFromName",
        }:
            continue
        if public and fn.name.startswith(public):
            fn.name = prefix + fn.name
            fn.is_static = False
    if driver and driver_api is not None:
        driver_api[:] = _driver_exports(module, abi_names)
    if public_types:
        # A single-header refresh must use current source, even before the
        # private implementation has been regenerated on disk.
        if not driver_api:
            driver_api = []
            native_provider(root, _DRIVER, driver_api=driver_api)
        module.function_decls.extend(driver_api)
    # Bootstrap functions cannot contain static locals or globals.
    output = re.sub(
        r"^static ",
        "static inline ",
        CEmitter().emit(
            module,
            validated=True,
            header_guards=source.stem not in _WINDOWS_OVERLAYS
            and any(record.is_structural for record in module.struct_defs),
        ),
        flags=re.MULTILINE,
    )
    if source.stem == "WebDomIds":
        output = f"#ifndef BTRC_WEB_DOM_IDS_H\n#define BTRC_WEB_DOM_IDS_H\n{output}\n#endif\n"
    if source.stem in {"WebDomPolicy", "WebDomViewsPolicy"}:
        # Derive page callbacks from Module references. The provider supplies
        # the sole typed declaration, including any pointer return type.
        page = root / source.with_name(source.stem.removesuffix("Policy") + ".c")
        exports = set(re.findall(r"\bModule\._(btrcWebDom\w+)\b", page.read_text(encoding="utf-8")))
        if source.stem == "WebDomViewsPolicy":
            # Public Wasm entry points used by embedders outside the bundled page.
            exports.update({
                "btrcWebDomSplitDragged", "btrcWebDomSplitToggled", "btrcWebDomTabsMoved",
                "btrcWebDomTableAnchor", "btrcWebDomTableCellChecked", "btrcWebDomTableCellSymbol",
                "btrcWebDomTableCellSymbolDrawing", "btrcWebDomTableCellText", "btrcWebDomTableRowOutline",
                "btrcWebDomTableRowSelected", "btrcWebDomSymbolDrawing",
            })
        output = re.sub(
            r"^(?:const )?\w+\*? (btrcWebDom\w+)\([^;{}]*\) \{",
            lambda match: ("BTRC_WEB_KEEPALIVE " if match[1] in exports else "") + match[0],
            output,
            flags=re.MULTILINE,
        )
    if toolkit_types:
        output = f"#ifdef BTRC_SHIM_RENAME_BUILTINS\n{aliases}\n#else\n{output}\n{lists}\n\n#endif\n"
    if abi_names:
        output = re.sub(
            r"\b(?:__btrc_fn_|BtrcGpu\w+_BTRC_GPU_)\w+\b",
            lambda m: abi_names.get(m[0], m[0]),
            output,
        )
    if source.stem in _WINDOWS_ABI:
        # C adjusts bounded array parameters to pointers. Keep each public
        # declaration's bound without changing private parameters of the same name.
        for function, params in re.findall(r"\b((?:windows_|host_wos_)\w+)\(([^(){};]*)\)\s*\{", text):
            for name, count in re.findall(r"const unsigned char (\w+)\[(\d+)\]", params):
                output = re.sub(
                    rf"(\b{function}\([^()]*?)const unsigned char\* {name}(?=[,)])",
                    rf"\g<1>const unsigned char {name}[{count}]",
                    output,
                )
        # Only the runtime may spell the compiler-reserved prefix.
        output = re.sub(r"\bwindows_(?=\w)", "__btrc_windows_", output)
        output = re.sub(r"\bhost_(?=wos_|daemon_init\b)", "btrc_", output)
    if source.stem in _WINDOWS_OVERLAYS:
        # POSIX headers must not leak guard macros or collide with the
        # including program's span layouts. Give each overlay private types.
        namespace = "btrc_win_" + source.stem + "_"
        output = output.replace(source.stem + "___btrc_span_", namespace + "span_")
        output = re.sub(r"\b(?:btrc_Span_|btrc_ZQ)", lambda m: namespace + m[0], output)
        # Avoid introducing bool, true and false macros in a POSIX overlay.
        output = re.sub(r"\bwin_", "btrc_win_", output).replace(
            "btrc_win_regmatch_t", "regmatch_t"
        )
        output = re.sub(
            r"\b(bool|true|false)\b",
            lambda m: {"bool": "_Bool", "true": "1", "false": "0"}[m[0]],
            output,
        )
        output = output.replace("#include <stdbool.h>\n", "")
    if browser_sinks:
        output = (
            "#ifndef __EMSCRIPTEN__\n"
            + "\n".join(browser_sinks.values())
            + "\n#endif\n"
            + output
        )
        output += (
            "\n#ifndef __EMSCRIPTEN__\n"
            + "".join(
                f"#undef {name}\n" for name in browser_sinks
            )
            + "#endif\n"
        )
    return GeneratedArtifact(
        source.with_suffix(".generated.h"), (output.rstrip() + "\n").encode("utf-8")
    )


# Only these modules may emit implementation headers. Shared source
# fragments are composed above and have no independent host symbols.
NATIVE_PROVIDERS = (
    "src/compiler/native_readers/JavaClassPolicy.btrc",
    "src/compiler/native_readers/NativeHeaderReaderPolicy.btrc",
    "src/runtime/core/Utf8.btrc",
    _DRIVER,
    _DRIVER_DIAGNOSTICS,
    _DRIVER_TYPES,
    "src/runtime/gpu/PipelineCachePolicy.btrc",
    "src/runtime/gpu/SpirvFuse.btrc",
    "src/runtime/windows-posix/FnmatchPolicy.btrc",
    "src/runtime/windows-posix/GlobPolicy.btrc",
    "src/runtime/windows-posix/MatchBytesPolicy.btrc",
    "src/runtime/windows-posix/RegexPolicy.btrc",
    "src/runtime/windows-posix/WinPathPolicy.btrc",
    "src/runtime/windows-win32/Win32ProcessPolicy.btrc",
    "src/runtime/windows-win32/WindowsBootstrapPolicy.btrc",
    "src/runtime/windows-win32/WindowsDaemonProtocol.btrc",
    "src/runtime/windows-win32/WindowsFilesystemPolicy.btrc",
    "src/runtime/windows-win32/WindowsImagePolicy.btrc",
    "src/runtime/windows-win32/WindowsLaunchAbi.btrc",
    "src/runtime/windows-win32/WindowsLaunchPolicy.btrc",
    "src/runtime/windows-win32/WindowsPolicy.btrc",
    "src/runtime/windows-win32/WindowsStoragePolicy.btrc",
    "src/runtime/windows-win32/WindowsUnavailable.btrc",
    "src/stdlib/Core/Text/Unicode/UnicodePolicy.btrc",
    "src/stdlib/GPU/AssetResidencyPolicy.btrc",
    "src/stdlib/GPU/Cuda/CollectivePolicy.btrc",
    "src/stdlib/GPU/Cuda/CudaPolicy.btrc",
    "src/stdlib/GPU/D3D12/D3D12Policy.btrc",
    "src/stdlib/GPU/Metal/MetalPolicy.btrc",
    "src/stdlib/GPU/Vulkan/VulkanBatchPolicy.btrc",
    "src/stdlib/GPU/Vulkan/VulkanDevicePolicy.btrc",
    "src/stdlib/GPU/Vulkan/VulkanPolicy.btrc",
    "src/stdlib/GPU/Vulkan/VulkanSurfacePolicy.btrc",
    "src/stdlib/GPU/Web/WebCanvasPolicy.btrc",
    "src/stdlib/GPU/Web/WebGPUPolicy.btrc",
    "src/stdlib/GPU/Worker/SharedGLPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Apple/ChannelQueuePolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Apple/CoreBluetoothPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Linux/LeSocketPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/MacOS/ClassicPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Native/AddressPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Posix/ChannelPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Windows/RfcommPolicy.btrc",
    "src/stdlib/Hardware/Bluetooth/Windows/WinRadioPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Android/GamepadsPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Apple/GameControllerPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Linux/EvdevPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Native/GamepadSlotsPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Web/WebGamepadPolicy.btrc",
    "src/stdlib/Hardware/Gamepad/Windows/XInputPolicy.btrc",
    "src/stdlib/Hardware/USB/Android/AndroidUsbPolicy.btrc",
    "src/stdlib/Hardware/USB/MacOS/UsbRegistryPolicy.btrc",
    "src/stdlib/Hardware/USB/Native/HostPolicy.btrc",
    "src/stdlib/Hardware/USB/Windows/WinUsbPolicy.btrc",
    "src/stdlib/Interop/Java/JavaRuntimePolicy.btrc",
    "src/stdlib/Media/Audio/Android/AAudioPolicy.btrc",
    "src/stdlib/Media/Audio/Android/AudioManagerPolicy.btrc",
    "src/stdlib/Media/Audio/Changes/AudioChangesPolicy.btrc",
    "src/stdlib/Media/Audio/IOS/RemoteIOPolicy.btrc",
    "src/stdlib/Media/Audio/Native/AudioDuplex.btrc",
    "src/stdlib/Media/Audio/Web/WebAudioPolicy.btrc",
    "src/stdlib/Media/Audio/Windows/WASAPIPolicy.btrc",
    "src/stdlib/Media/Image/ImageDecodePolicy.btrc",
    "src/stdlib/Media/MIDI/Android/AMidiPolicy.btrc",
    "src/stdlib/Media/MIDI/Apple/CoreMidiPolicy.btrc",
    "src/stdlib/Media/MIDI/Linux/AlsaSequencerPolicy.btrc",
    "src/stdlib/Media/MIDI/Native/MidiPolicy.btrc",
    "src/stdlib/Media/MIDI/Web/WebMidiModel.btrc",
    "src/stdlib/Media/MIDI/Web/WebMidiPolicy.btrc",
    "src/stdlib/Media/MIDI/Windows/WinMMPolicy.btrc",
    "src/stdlib/Media/Realtime/Apple/WorkerThreadsPolicy.btrc",
    "src/stdlib/Media/Realtime/Linux/RealtimeKitPolicy.btrc",
    "src/stdlib/Media/Realtime/Native/WorkerPoolPolicy.btrc",
    "src/stdlib/Media/Realtime/Posix/WorkerThreadsPolicy.btrc",
    "src/stdlib/Media/Realtime/Windows/WorkerThreadsPolicy.btrc",
    "src/stdlib/Net/HTTP/Android/JSSEEnginePolicy.btrc",
    "src/stdlib/Net/HTTP/Android/JSSENamePolicy.btrc",
    "src/stdlib/Net/HTTP/Android/JSSESocketPolicy.btrc",
    "src/stdlib/Net/HTTP/Android/JSSETrustPolicy.btrc",
    "src/stdlib/Net/HTTP/Apple/NetworkTLSPolicy.btrc",
    "src/stdlib/Net/HTTP/Apple/URLSessionPolicy.btrc",
    "src/stdlib/Net/HTTP/Unix/ClientResolverPolicy.btrc",
    "src/stdlib/Net/HTTP/Windows/WinHttpTransportPolicy.btrc",
    "src/stdlib/Net/IPC/SessionPlatformPolicy.btrc",
    "src/stdlib/Net/IPC/SessionPolicy.btrc",
    "src/stdlib/Net/IPC/Windows/RecordSocketPolicy.btrc",
    "src/stdlib/Net/Sockets/Windows/Win32SocketsPolicy.btrc",
    "src/stdlib/Net/TLS/Windows/TrustStorePolicy.btrc",
    "src/stdlib/System/CloudFiles/Windows/CloudFilesPolicy.btrc",
    "src/stdlib/System/CloudFiles/Windows/WinCloudPolicy.btrc",
    "src/stdlib/System/FUSE/MacOS/Extension/FSKitVolumePolicy.btrc",
    "src/stdlib/System/FUSE/MacOS/FSKitHostPolicy.btrc",
    "src/stdlib/System/FUSE/Native/FSHostPolicy.btrc",
    "src/stdlib/System/FUSE/Windows/ProjectedFSPolicy.btrc",
    "src/stdlib/System/FileSystem/Android/AppDirectoriesPolicy.btrc",
    "src/stdlib/System/FileSystem/Apple/FoundationTrashPolicy.btrc",
    "src/stdlib/System/FileSystem/ColumnTablePolicy.btrc",
    "src/stdlib/System/FileSystem/DirectoryEnumeratorPolicy.btrc",
    "src/stdlib/System/FileSystem/FileWatchEvents.btrc",
    "src/stdlib/System/FileSystem/Linux/TrashPolicy.btrc",
    "src/stdlib/System/FileSystem/LinuxKernel/InotifyPolicy.btrc",
    "src/stdlib/System/FileSystem/MacOS/MacOSFileWatcherPolicy.btrc",
    "src/stdlib/System/FileSystem/MappedRegionPolicy.btrc",
    "src/stdlib/System/FileSystem/Unix/PosixFileTransferPolicy.btrc",
    "src/stdlib/System/FileSystem/Web/PersistentStorePolicy.btrc",
    "src/stdlib/System/FileSystem/Windows/DirectoryChangesPolicy.btrc",
    "src/stdlib/System/FileSystem/Windows/FileTransferPolicy.btrc",
    "src/stdlib/System/FileSystem/Windows/ShellTrashPolicy.btrc",
    "src/stdlib/System/IPC/RecordRingPolicy.btrc",
    "src/stdlib/System/IPC/ShmRecordPolicy.btrc",
    "src/stdlib/System/IPC/ShmRecordRingPolicy.btrc",
    "src/stdlib/System/IPC/ShmRingPolicy.btrc",
    "src/stdlib/System/IPC/SnapshotCellPolicy.btrc",
    "src/stdlib/System/IPC/Unix/ShmRegionPolicy.btrc",
    "src/stdlib/System/IPC/Web/WebShmRegionPolicy.btrc",
    "src/stdlib/System/IPC/Windows/WinShmRegionPolicy.btrc",
    "src/stdlib/System/Memory/ExecutableMemoryPolicy.btrc",
    "src/stdlib/System/Platform/Windows/PerformanceClockPolicy.btrc",
    "src/stdlib/System/Power/Native/PowerLifecyclePolicy.btrc",
    "src/stdlib/System/Power/Native/PowerPolicy.btrc",
    "src/stdlib/System/Process/DetachedPosixPolicy.btrc",
    "src/stdlib/System/Process/DetachedSpawnPolicy.btrc",
    "src/stdlib/System/Process/DetachedWindowsPolicy.btrc",
    "src/stdlib/System/Terminal/Windows/ConPTYPolicy.btrc",
    "src/stdlib/UI/Native/Android/AndroidDrawnPolicy.btrc",
    "src/stdlib/UI/Native/Android/AndroidPixels.btrc",
    "src/stdlib/UI/Native/Android/AndroidSharedFramePolicy.btrc",
    "src/stdlib/UI/Native/Android/AndroidShimPolicy.btrc",
    "src/stdlib/UI/Native/Android/AndroidViewsPolicy.btrc",
    "src/stdlib/UI/Native/Apple/FilePickerPolicy.btrc",
    "src/stdlib/UI/Native/Apple/WebKitPolicy.btrc",
    "src/stdlib/UI/Native/Canvas2DListPolicy.btrc",
    "src/stdlib/UI/Native/Canvas2DQuartzPolicy.btrc",
    "src/stdlib/UI/Native/Canvas2DRasterPolicy.btrc",
    "src/stdlib/UI/Native/IOS/UIKitControlsPolicy.btrc",
    "src/stdlib/UI/Native/IOS/UIKitDrawnPolicy.btrc",
    "src/stdlib/UI/Native/IOS/UIKitListPolicy.btrc",
    "src/stdlib/UI/Native/IOS/UIKitShimPolicy.btrc",
    "src/stdlib/UI/Native/Linux/DmaBufReceiverPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/AlertPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/ButtonPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/ClipboardPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/ControlTextPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/CursorPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/DrawnAccessibilityPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/EditBufferPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/GPUConnectionPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/InputPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/KeymapPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/LabelPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/MenusPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/PlatformPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/ScenePolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/SelectPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/SharedFrameCapturePolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/SharedFrameGlesPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/SharedFramePolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/TextFieldPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/TextInputPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/TextLinesPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/TooltipPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/TouchInputPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/UnicodeBridgePolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/WaylandCanvasPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/WaylandSurfacePolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/WindowPolicy.btrc",
    "src/stdlib/UI/Native/Linux/Wayland/WirePolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitControlsPolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitDisplayLinkPolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitFilePickerPolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitRecycledTablePolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitTelemetryPolicy.btrc",
    "src/stdlib/UI/Native/MacOS/AppKitWindowModesPolicy.btrc",
    "src/stdlib/UI/Native/SharedFramePolicy.btrc",
    "src/stdlib/UI/Native/Shim/JsonBuffer.btrc",
    "src/stdlib/UI/Native/Shim/MenuPolicy.btrc",
    "src/stdlib/UI/Native/Shim/ShimAccessibilityPolicy.btrc",
    "src/stdlib/UI/Native/Shim/ShimToolkitTypes.btrc",
    "src/stdlib/UI/Native/Shim/ShimDispatchPolicy.btrc",
    "src/stdlib/UI/Native/Shim/ShimEventQueuePolicy.btrc",
    "src/stdlib/UI/Native/Shim/ShimInjectPolicy.btrc",
    "src/stdlib/UI/Native/Shim/ShimScreenshot.btrc",
    "src/stdlib/UI/Native/Shim/ShimTelemetry.btrc",
    "src/stdlib/UI/Native/Shim/ShimTelemetryHost.btrc",
    "src/stdlib/UI/Native/Shim/ShimTelemetryLinux.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkCanvasPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkControlsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkDialogsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkDrawingPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkExternalPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkMenusPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkSurfacePolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkViewsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkWidgetPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/GTK/GtkWindowPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/Qt/QtControlsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/Qt/QtSharedFramePolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/Qt/QtViewsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/Qt/QtWaylandPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/Qt/QtWindowPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/ToolkitEvents.btrc",
    "src/stdlib/UI/Native/Toolkits/ToolkitFeed.btrc",
    "src/stdlib/UI/Native/Toolkits/ToolkitPicture.btrc",
    "src/stdlib/UI/Native/Toolkits/ToolkitWindow.btrc",
    "src/stdlib/UI/Native/Toolkits/WaylandFramesPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WaylandModesPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinRTPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinUIBootstrapPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinUICapturePolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinUIControlsPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinUIToolkitPolicy.btrc",
    "src/stdlib/UI/Native/Toolkits/WinUI/WinUIXamlPolicy.btrc",
    "src/stdlib/UI/Native/Tray/Windows/Win32TrayPolicy.btrc",
    "src/stdlib/UI/Native/Web/WebAccessibilityPolicy.btrc",
    "src/stdlib/UI/Native/Web/WebDomCanvas2DPolicy.btrc",
    "src/stdlib/UI/Native/Web/WebDomFramePolicy.btrc",
    "src/stdlib/UI/Native/Web/WebDomIds.btrc",
    "src/stdlib/UI/Native/Web/WebDomPolicy.btrc",
    "src/stdlib/UI/Native/Web/WebDomViewsPolicy.btrc",
    "src/stdlib/UI/Native/Web/WebElements.btrc",
    "src/stdlib/UI/Native/WebView/Linux/GtkWebPolicy.btrc",
    "src/stdlib/UI/Native/Windows/UIAMappingPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32AccessibilityPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32Canvas2DPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32ControlsPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32LookPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32MenusPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32PaintPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32PixelsPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32SharedFramePolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32ShimPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32SurfacePolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32ClipboardPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32TouchesPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32ViewsPolicy.btrc",
    "src/stdlib/UI/Native/Windows/Win32WebPolicy.btrc",
)


def native_providers(root: Path) -> tuple[GeneratedArtifact, ...]:
    driver_api: list[IRFunctionDecl] = []
    return tuple(
        native_provider(root, path, driver_api=driver_api) for path in NATIVE_PROVIDERS
    )
