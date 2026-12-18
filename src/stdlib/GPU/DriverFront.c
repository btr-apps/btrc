/* btrc-native-justification: abi — compiles the C driver front into every program that loads Library.GPU.Driver. */
/* Include the front first so it selects the POSIX interfaces it needs
 * before the SPIR-V implementation includes any system headers. */
#include "../../runtime/gpu/btrc_gpu.c"
#include "../../runtime/gpu/btrc_gpu_spirv_fuse.c"
