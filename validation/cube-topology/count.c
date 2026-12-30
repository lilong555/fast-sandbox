// SPDX-License-Identifier: Apache-2.0
// Count entries added for the 0xb and 0x1f leaves that describe the vCPU topology.
#include <assert.h>
#include <fcntl.h>
#include <linux/kvm.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <unistd.h>

int main(void) {
    const unsigned capacity = 256;
    struct kvm_cpuid2 *cpu = calloc(1, sizeof(*cpu) + capacity * sizeof(*cpu->entries));
    assert(cpu);
    cpu->nent = capacity;
    int kvm = open("/dev/kvm", O_RDWR | O_CLOEXEC);
    assert(kvm >= 0 && ioctl(kvm, KVM_GET_API_VERSION, 0) == KVM_API_VERSION);
    if (ioctl(kvm, KVM_GET_SUPPORTED_CPUID, cpu) < 0) {
        perror("KVM_GET_SUPPORTED_CPUID");
        return EXIT_FAILURE;
    }
    close(kvm);
    assert(cpu->nent > 0 && cpu->nent <= capacity);
    unsigned b = 0, f = 0, brand = 0, basic = 0;
    for (unsigned i = 0; i < cpu->nent; ++i) {
        const struct kvm_cpuid_entry2 *e = &cpu->entries[i];
        if (e->function == 0) basic = e->eax;
        if (e->function == 0xb && e->index < 2) b |= 1u << e->index;
        if (e->function == 0x1f && e->index < 3) f |= 1u << e->index;
        if (e->function >= 0x80000002 && e->function <= 0x80000004) ++brand;
    }
    const unsigned added = 5 - __builtin_popcount(b) - __builtin_popcount(f);
    const unsigned plain = cpu->nent + 3 - brand;
    assert(basic);
    const unsigned adjusted = plain + added - (basic < 0x1f ? 3 - __builtin_popcount(f) : 0);
    printf("TOPOLOGY {\"kvm\":%u,\"brand\":%u,\"mask_b\":%u,\"mask_1f\":%u,"
           "\"added\":%u,\"plain\":%u,\"configured\":%u,\"max_basic\":%u,\"adjusted\":%u}\n",
           cpu->nent, brand, b, f, added, plain, plain + added, basic, adjusted);
    free(cpu);
    return 0;
}
