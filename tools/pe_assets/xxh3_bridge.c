/* Minimal shared library exposing duck_xxhash.h's XXH3_64bits to Python
 * so generated PEDUCK01 model-index.bin hashes are bit-identical to PsyZ. */
#define XXH_STATIC_LINKING_ONLY
#define XXH_IMPLEMENTATION
#include "../../third_party/psyz/psyz/src/platform/duck_xxhash.h"
#include <stdint.h>
#include <stddef.h>

#ifdef _WIN32
__declspec(dllexport)
#endif
uint64_t pe_xxh3_64(const void *data, size_t len) {
    return XXH3_64bits(data, len);
}
