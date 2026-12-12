/* DivisionRepro <file.metal>...: Metal's integer division miscompile in the
 * render stages.
 *
 * DivisionRepro.metal is the body btrc emitted for
 * tests/corpus/gpu/GpuSignedDivision.btrc before the MSL emitter hid
 * constant numerators, as a vertex function (btrc_vdivide, rasterization
 * off) and a fragment function (btrc_fdivide, one pixel per case). On an
 * M1 Max both returned 858993471 for 0xffffffffu / 5u, as the compute kernel
 * did. Each file runs in both stages on the corpus program's inputs; a line
 * names each wrong result, then "<file> <stage>: <n> wrong". Exit status 1
 * when anything is wrong, 77 when there is no Metal device.
 * tests/unit/python/test_metal_division_repro.py runs it. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <limits.h>

static int32_t quotient(int32_t a, int32_t b) {
    if (b == 0) { return 0; }
    if (b == -1) { return a == INT_MIN ? a : -a; }
    return a / b;
}
static int32_t remainder_of(int32_t a, int32_t b) { return (b == 0 || b == -1) ? 0 : a % b; }

int main(int argc, char** argv) {
    int failures = 0;
    @autoreleasepool {
        enum { N = 20 };
        int32_t as[N] = {-1, 5, 6, -6, -6, 17, -17, -17, INT_MIN, INT_MIN, 7, -7, 2147483647, -100, 100, 0, -1, 1, -5, 12};
        int32_t bs[N] = {1872873764, -5, -5, 5, -5, -16, 16, -16, -1, 3, 0, 0, -2, 7, -7, -3, -1, INT_MIN, 2, 5};
        uint32_t uniforms[8] = {N, 1, 1, 0, N, N, N * 6, 0};
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (device == nil) { return 77; }
        for (int pass = 0; pass < 2 * (argc - 1); pass++) {
            int file = 1 + pass / 2;
            bool fragment = (pass % 2) == 1;
            NSString* source = [NSString stringWithContentsOfFile:@(argv[file]) encoding:NSUTF8StringEncoding error:nil];
            MTLCompileOptions* options = [MTLCompileOptions new];
#if __MAC_OS_X_VERSION_MAX_ALLOWED >= 150000
            if (@available(macOS 15.0, *)) {
                options.mathMode = MTLMathModeSafe;
            } else
#endif
            {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
                options.fastMathEnabled = NO;
#pragma clang diagnostic pop
            }
            NSError* error = nil;
            id<MTLLibrary> library = [device newLibraryWithSource:source options:options error:&error];
            if (library == nil) { NSLog(@"%@", error); return 1; }
            MTLRenderPipelineDescriptor* described = [MTLRenderPipelineDescriptor new];
            described.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
            if (fragment) {
                described.vertexFunction = [library newFunctionWithName:@"btrc_fullscreen"];
                described.fragmentFunction = [library newFunctionWithName:@"btrc_fdivide"];
            } else {
                described.vertexFunction = [library newFunctionWithName:@"btrc_vdivide"];
                described.rasterizationEnabled = NO;
            }
            id<MTLRenderPipelineState> pipeline = [device newRenderPipelineStateWithDescriptor:described error:&error];
            if (pipeline == nil) { NSLog(@"%@", error); return 1; }
            MTLTextureDescriptor* textureDescribed = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:N height:1 mipmapped:NO];
            textureDescribed.usage = MTLTextureUsageRenderTarget;
            textureDescribed.storageMode = MTLStorageModePrivate;
            id<MTLTexture> target = [device newTextureWithDescriptor:textureDescribed];
            id<MTLBuffer> u = [device newBufferWithBytes:uniforms length:sizeof uniforms options:MTLResourceStorageModeShared];
            id<MTLBuffer> a = [device newBufferWithBytes:as length:sizeof as options:MTLResourceStorageModeShared];
            id<MTLBuffer> b = [device newBufferWithBytes:bs length:sizeof bs options:MTLResourceStorageModeShared];
            id<MTLBuffer> o = [device newBufferWithLength:N * 6 * 4 options:MTLResourceStorageModeShared];
            MTLRenderPassDescriptor* described_pass = [MTLRenderPassDescriptor renderPassDescriptor];
            described_pass.colorAttachments[0].texture = target;
            described_pass.colorAttachments[0].loadAction = MTLLoadActionClear;
            described_pass.colorAttachments[0].storeAction = MTLStoreActionDontCare;
            id<MTLCommandQueue> queue = [device newCommandQueue];
            id<MTLCommandBuffer> buffer = [queue commandBuffer];
            id<MTLRenderCommandEncoder> encoder = [buffer renderCommandEncoderWithDescriptor:described_pass];
            [encoder setRenderPipelineState:pipeline];
            if (fragment) {
                [encoder setFragmentBuffer:u offset:0 atIndex:0];
                [encoder setFragmentBuffer:a offset:0 atIndex:1];
                [encoder setFragmentBuffer:b offset:0 atIndex:2];
                [encoder setFragmentBuffer:o offset:0 atIndex:3];
                [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            } else {
                [encoder setVertexBuffer:u offset:0 atIndex:0];
                [encoder setVertexBuffer:a offset:0 atIndex:1];
                [encoder setVertexBuffer:b offset:0 atIndex:2];
                [encoder setVertexBuffer:o offset:0 atIndex:3];
                [encoder drawPrimitives:MTLPrimitiveTypePoint vertexStart:0 vertexCount:N];
            }
            [encoder endEncoding];
            [buffer commit];
            [buffer waitUntilCompleted];
            const char* stage = fragment ? "fragment" : "vertex";
            const int32_t* r = o.contents;
            int wrong = 0;
            for (int k = 0; k < N; k++) {
                uint32_t ub = (uint32_t)bs[k];
                int32_t expect[6] = {quotient(as[k], bs[k]), remainder_of(as[k], bs[k]), quotient(-7, bs[k]), (int32_t)(ub == 0 ? 0 : 0xffffffffu / ub), (int32_t)(ub == 0 ? 0 : 0xffffffffu % ub), as[k] < 0 ? 1 : 10};
                for (int v = 0; v < 6; v++) {
                    if (r[k * 6 + v] != expect[v]) {
                        printf("%s %s: case %d (%d, %d) result %d: got %d, expected %d\n", argv[file], stage, k, as[k], bs[k], v, r[k * 6 + v], expect[v]);
                        wrong++;
                    }
                }
            }
            printf("%s %s: %d wrong\n", argv[file], stage, wrong);
            failures += wrong;
        }
    }
    return failures == 0 ? 0 : 1;
}
