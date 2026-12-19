// pocketarch-securecall: libFuzzer target for what reads the offer SMS from strangers (decode()
// and the gate). Run by tests/telephony/test_securecall_offer.py with AddressSanitizer and
// UBSan; any crash, leak or undefined behaviour fails the test. The first bytes pick the sender
// number and the clock, so the gate's limits and memory are fuzzed as well.
#include "guard.h"
#include "offer.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>

using namespace securecall;

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size)
{
    static Guard guard;
    static std::int64_t now = 1797600000;

    auto offer = decode(data, size);
    if (offer) {
        // What decode() accepts, encode() makes again byte for byte
        auto again = encode(*offer);
        if (!std::equal(again.begin(), again.end(), data))
            __builtin_trap();
    }

    std::string number = size ? std::string(1, char('0' + data[0] % 8)) : "";
    now += size ? data[size - 1] % 90 : 1;
    guard.check(number, data, size, now, nullptr);
    return 0;
}
