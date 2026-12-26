"""Chrome without a window: `chrome` draws with this computer's GPU, and `chrome-swiftshader` with SwiftShader, which is a
GPU in software. A program has threads there. In `chrome-one-thread` it has none, as in a page that the browser doesn't
isolate. Each run has a browser and a profile of its own, never the person's.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from tests import real_headers, web_chrome

from . import HOME, Device, Streams, alone
from .page import Page

VULKAN = "--enable-features=Vulkan,DefaultANGLEVulkan,VulkanFromANGLE", "--use-angle=vulkan"
GPUS = {"chrome": VULKAN, "chrome-one-thread": VULKAN,
        "chrome-swiftshader": ("--use-webgpu-adapter=swiftshader", "--enable-unsafe-swiftshader", "--use-angle=swiftshader")}


class Web(Device):
    target, processor, has_files, shares_files = "web", "wasm32_threads", False, True  # the page asks its server for files
    lacks = {
        "a page has no files": ["test_system_files", "test_text_bytes.SystemText.test_a_name_keeps_the_bytes_that_the_system_gave",
                                "test_stdlib_platform_erg.TestPlatformErgonomicsAndBlake2s.test_mapped_file_normal_empty_errors_and_closes_e0141",
                                "test_stdlib_platform_erg.TestPlatformErgonomicsAndBlake2s."
                                "test_system_file_ergonomics_uid_atomic_mode_and_open_read_write",
                                "test_stdlib_system_net.TestLibrarySystem.test_file_and_directory_lifecycle"],
        "a page has no sockets": [
            "test_net_http", "test_net_limits", "test_net_sockets", "test_net_trust", "test_net_uploads", "test_stdlib_tls",
            "test_stdlib_tls_protocol", "test_stdlib_tls_records", "test_stdlib_system_net.TestLibraryNet",
            "test_stdlib_x509.TestStdlibX509AndCrypto.test_asn1_hardening_and_x509_v3_critical_nameconstraints_dfs_and_truststore",
            "test_stdlib_x509.TestStdlibX509AndCrypto.test_directory_name_constraints_and_distrusted_certificates",
            "test_crypto_memory.TestSecretsAreWiped",
            "test_crypto_answers.TestBrokenRandomSource",
            "test_crypto_pqc.TestPostQuantumCrypto.test_tls13_hybrid_x25519mlkem768_openssl_and_hrr"],
        "a page has no signals, and other numbers for errors": ["test_system_codes"],
        "a page has no processes, no environment and no POSIX": [
            "test_stdlib_system_net.TestLibrarySystem.test_tables_error_path_and_env_clock",
            "test_stdlib_platform_erg.TestPlatformErgonomicsAndBlake2s.test_app_dirs_cross_platform_live_and_traversal_rejection",
            "test_core_text.TextForC.test_a_list_of_texts_with_a_nul_in_one_is_refused_and_released",  # it asks for its memory
            "test_system_process", "test_stdlib_system_net.TestLibrarySystem.test_process_terminal_and_power",
            "test_stdlib_platform_erg.TestPlatformErgonomicsAndBlake2s.test_process_find_executable_and_executable_path"]}

    def __init__(self, name: str):
        super().__init__(name)
        self.processor = "wasm32" if name.endswith("-one-thread") else self.processor

    def compiler(self) -> tuple[list[str], Path | None]:
        program, headers = real_headers.zig()
        with alone(HOME / "web-headers.lock"):
            if not (HOME / "web-headers/include/stdio.h").exists():
                real_headers._together(("wasm-wasi-musl", "generic-musl"), headers, HOME / "web-headers")
        threads = ["-mcpu=generic+atomics+bulk_memory"] if self.processor == "wasm32_threads" else []
        return [str(program), "cc", "-target", "wasm32-wasi-musl", *threads], HOME / "web-headers"


class Browser(Web):
    def missing(self) -> str:
        return "there is no Chrome" if web_chrome.find_chrome() is None else "" if real_headers.zig() else "a program for the web needs zig"

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        os.environ.setdefault("BTRC_CHROME_HOME", str(HOME))
        gpu = () if GPUS[self.name] is VULKAN and sys.platform == "darwin" else GPUS[self.name]  # Metal needs no words
        with (Page(program, arguments) as page,
              web_chrome.Chrome(1000, 700, 1.0, timeout + 60, "--enable-unsafe-webgpu", *gpu) as chrome):
            chrome.open(page.url)
            return page.result(timeout, streams, chrome.told)


DEVICE = Browser
