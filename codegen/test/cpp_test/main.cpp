#include "protocol.hpp"
#include <cstdio>
#include <cassert>
#include <cstring>

using namespace nemesis;

#define TEST(name) printf("  TEST: %s ... ", name)
#define PASS()     printf("PASS\n")

int main() {
    printf("=== C++ Round-trip tests ===\n");

    // -- UpdateConfig --
    TEST("UpdateConfig round-trip");
    {
        UpdateConfig orig;
        orig.id = 0xDEADBEEF;
        orig.content.Size = 5;
        orig.content.Data = {0x68, 0x65, 0x6c, 0x6c, 0x6f};
        orig.content.Some = {1337, 42};

        ByteWriter w;
        orig.write(w);
        printf("(%zu bytes) ", w.size());

        ByteReader r(w.data().data(), w.data().size());
        UpdateConfig decoded;
        decoded.read(r);

        assert(orig.id == decoded.id);
        assert(orig.content.Size == decoded.content.Size);
        assert(orig.content.Data == decoded.content.Data);
        assert(orig.content.Some == decoded.content.Some);
        PASS();
    }

    // -- UpdateConfigResp --
    TEST("UpdateConfigResp round-trip");
    {
        UpdateConfigResp orig;
        orig.config_type = ConfigType::SHARED;

        ByteWriter w;
        orig.write(w);
        printf("(%zu bytes) ", w.size());

        ByteReader r(w.data().data(), w.data().size());
        UpdateConfigResp decoded;
        decoded.read(r);

        assert(orig.config_type == decoded.config_type);
        PASS();
    }

    // -- UserInfoResp with optional fields --
    TEST("UserInfoResp optional fields");
    {
        UserInfoResp orig;
        orig.id = 42;
        orig.username.Size = 4;
        orig.username.Data = {0x74, 0x65, 0x73, 0x74};
        // avatar_url left as nullopt
        orig.expire_time = uint64_t(1700000000);

        ByteWriter w;
        orig.write(w);
        printf("(%zu bytes) ", w.size());

        ByteReader r(w.data().data(), w.data().size());
        UserInfoResp decoded;
        decoded.read(r);

        assert(decoded.id == 42);
        assert(!decoded.avatar_url.has_value());
        assert(decoded.expire_time.has_value());
        assert(decoded.expire_time.value() == 1700000000);
        PASS();
    }

    // -- Ping (empty) --
    TEST("Ping empty packet");
    {
        Ping orig;
        ByteWriter w;
        orig.write(w);
        assert(w.size() == 0);

        ByteReader r(w.data().data(), w.data().size());
        Ping decoded;
        decoded.read(r);
        PASS();
    }

    // -- Dispatch --
    TEST("Dispatch server (UpdateConfig)");
    {
        UpdateConfig pkt;
        pkt.id = 0xCAFE;

        ByteWriter w;
        pkt.write(w);

        ByteReader r(w.data().data(), w.data().size());
        server_handler_t handler;
        bool got = false;
        handler.on_UpdateConfig = [&](UpdateConfig& p) {
            assert(p.id == 0xCAFE);
            got = true;
        };
        dispatch_server(static_cast<uint16_t>(Opcode::UpdateConfig), r, handler);
        assert(got);
        PASS();
    }

    printf("\n=== ALL C++ TESTS PASSED ===\n");
    return 0;
}
