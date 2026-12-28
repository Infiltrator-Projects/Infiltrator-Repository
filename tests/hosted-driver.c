// SPDX-License-Identifier: GPL-3.0-or-later
#include <dlfcn.h>
#include <string.h>
#include <infiltratr/filesystem_module_v2.h>

int main(int argc, char **argv)
{
    if (argc != 3) return 1;
    void *lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!lib) return 1;
    void *symbol = dlsym(lib, IFS_FS_COMMON_EXPORT_V2);
    IfsFsModuleApiEntryV2 entry = NULL;
    _Static_assert(sizeof(entry) == sizeof(symbol), "Unexpected ABI");
    memcpy(&entry, &symbol, sizeof(entry));
    const IfsFsModuleApiV2 *api = entry ? entry() : NULL;
    const uint64_t profiles = IFS_FS_PROFILE_HOSTED | IFS_FS_PROFILE_FREESTANDING |
                              IFS_FS_PROFILE_FIRMWARE;
    int valid = api && ifs_fs_api_v2_valid(api, argv[2]) &&
                (api->runtime_profiles & profiles) == profiles;
    return dlclose(lib) || !valid;
}
