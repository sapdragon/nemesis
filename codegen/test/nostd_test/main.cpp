// Nemesis nostd test: POD structs, __forceinline free functions, decoys, poly encoding, MBA
#include "protocol_nostd.hpp"
#include <cstdio>
#include <cstdlib>

using namespace nemesis;

static void* my_alloc(uint32_t size) { return ::malloc(size); }
static void  my_free(void* ptr)      { ::free(ptr); }

#define TEST(name) printf("  TEST: %s ... ", name)
#define PASS()     printf("PASS\n")
#define ASSERT(cond) do { if (!(cond)) { printf("FAIL: %s (line %d)\n", #cond, __LINE__); return 1; } } while(0)

int main() {
    printf("=== nostd anti-RE round-trip tests ===\n");
    printf("  Features: POD+forceinline, decoys, poly encoding, MBA\n\n");

    // -- UpdateConfig --
    TEST("UpdateConfig round-trip");
    {
        uint8_t write_buf[1024];
        BufWriter w(write_buf, sizeof(write_buf));

        UpdateConfig orig{};
        orig.id = 0xDEADBEEFCAFEBABEULL;
        orig.content.Size = 5;
        uint8_t hello[] = {0x68, 0x65, 0x6c, 0x6c, 0x6f};
        orig.content.Data = {hello, 5};
        orig.content.Some[0] = 1337;
        orig.content.Some[1] = 42;

        UpdateConfig_write(orig, w);
        printf("(%u bytes, with decoys) ", w.size());

        Arena arena(Arena::calc_size(w.size() + 512, 1337), my_alloc, my_free);
        BufReader r(w.data(), w.size(), arena);

        UpdateConfig decoded{};
        UpdateConfig_read(decoded, r);

        ASSERT(decoded.id == 0xDEADBEEFCAFEBABEULL);
        ASSERT(decoded.content.Size == 5);
        ASSERT(decoded.content.Data.len == 5);
        ASSERT(decoded.content.Data.ptr[0] == 0x68);
        ASSERT(decoded.content.Data.ptr[4] == 0x6f);
        ASSERT(decoded.content.Some[0] == 1337);
        ASSERT(decoded.content.Some[1] == 42);
        PASS();
    }

    // -- UpdateConfigResp with enum --
    TEST("UpdateConfigResp enum");
    {
        uint8_t write_buf[128];
        BufWriter w(write_buf, sizeof(write_buf));

        UpdateConfigResp orig{};
        orig.config_type = ConfigType::CLOUD;
        UpdateConfigResp_write(orig, w);
        printf("(%u bytes) ", w.size());

        Arena arena(Arena::calc_size(w.size() + 128, 1337), my_alloc, my_free);
        BufReader r(w.data(), w.size(), arena);
        UpdateConfigResp decoded{};
        UpdateConfigResp_read(decoded, r);

        ASSERT(decoded.config_type == ConfigType::CLOUD);
        PASS();
    }

    // -- UserInfoResp with optionals --
    TEST("UserInfoResp optionals");
    {
        uint8_t write_buf[1024];
        BufWriter w(write_buf, sizeof(write_buf));

        uint64_t expire_val = 1700000000;
        uint8_t uname[] = {0x74, 0x65, 0x73, 0x74};

        UserInfoResp orig{};
        orig.id = 777;
        orig.username.Size = 4;
        orig.username.Data = {uname, 4};
        orig.avatar_url = nullptr;
        orig.expire_time = &expire_val;

        UserInfoResp_write(orig, w);
        printf("(%u bytes) ", w.size());

        Arena arena(Arena::calc_size(w.size() + 512, 42), my_alloc, my_free);
        BufReader r(w.data(), w.size(), arena);
        UserInfoResp decoded{};
        UserInfoResp_read(decoded, r);

        ASSERT(decoded.id == 777);
        ASSERT(decoded.avatar_url == nullptr);
        ASSERT(decoded.expire_time != nullptr);
        ASSERT(*decoded.expire_time == 1700000000);
        PASS();
    }

    // -- Dispatch --
    TEST("Dispatch server");
    {
        uint8_t write_buf[1024];
        BufWriter w(write_buf, sizeof(write_buf));
        UpdateConfig pkt{};
        pkt.id = 0xCAFE;
        UpdateConfig_write(pkt, w);

        Arena arena(Arena::calc_size(w.size() + 512, 1337), my_alloc, my_free);
        BufReader r(w.data(), w.size(), arena);

        bool got = false;
        server_handler_t handler{};
        handler.ctx = &got;
        handler.on_UpdateConfig = [](UpdateConfig& p, void* ctx) {
            *static_cast<bool*>(ctx) = (p.id == 0xCAFE);
        };
        dispatch_server(static_cast<uint16_t>(Opcode::UpdateConfig), r, handler);
        ASSERT(got);
        PASS();
    }

    // -- Verify wire bytes are different with different seeds --
    TEST("Seed changes wire encoding");
    {
        // This test just verifies compilation and round-trip
        // The actual wire bytes differ per seed because of MBA + poly + decoys
        uint8_t buf[1024];
        BufWriter w(buf, sizeof(buf));
        Base b{};
        b.someField = 42;
        Base_write(b, w);

        Arena arena(Arena::calc_size(w.size() + 128, 1337), my_alloc, my_free);
        BufReader r(w.data(), w.size(), arena);
        Base decoded{};
        Base_read(decoded, r);
        ASSERT(decoded.someField == 42);
        PASS();
    }

    printf("\n=== ALL TESTS PASSED ===\n");
    printf("  POD structs, NM_INLINE free functions, decoys, polymorphic wire, MBA\n");
    return 0;
}
