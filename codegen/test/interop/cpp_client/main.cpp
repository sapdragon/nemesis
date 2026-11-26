// Nemesis protocol interop test: C++ client talking to Go server
// Wire frame: [2B opcode LE][4B payload_len LE][payload]

#include "protocol.hpp"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cassert>

#ifdef _WIN32
  #include <winsock2.h>
  #include <ws2tcpip.h>
  #pragma comment(lib, "ws2_32.lib")
  using sock_t = SOCKET;
  #define SOCK_INVALID INVALID_SOCKET
#else
  #include <sys/socket.h>
  #include <netinet/in.h>
  #include <arpa/inet.h>
  #include <unistd.h>
  using sock_t = int;
  #define SOCK_INVALID (-1)
  #define closesocket close
#endif

using namespace nemesis;

// ---------- helpers ----------

static void net_init() {
#ifdef _WIN32
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        fprintf(stderr, "WSAStartup failed\n");
        exit(1);
    }
#endif
}

static void net_cleanup() {
#ifdef _WIN32
    WSACleanup();
#endif
}

static bool send_all(sock_t s, const void* data, size_t len) {
    const char* p = static_cast<const char*>(data);
    while (len > 0) {
        int sent = send(s, p, static_cast<int>(len), 0);
        if (sent <= 0) return false;
        p += sent;
        len -= sent;
    }
    return true;
}

static bool recv_all(sock_t s, void* data, size_t len) {
    char* p = static_cast<char*>(data);
    while (len > 0) {
        int got = recv(s, p, static_cast<int>(len), 0);
        if (got <= 0) return false;
        p += got;
        len -= got;
    }
    return true;
}

static bool send_frame(sock_t s, uint16_t opcode, const ByteWriter& w) {
    uint8_t hdr[6];
    hdr[0] = opcode & 0xFF;
    hdr[1] = (opcode >> 8) & 0xFF;
    uint32_t len = static_cast<uint32_t>(w.size());
    hdr[2] = len & 0xFF;
    hdr[3] = (len >> 8) & 0xFF;
    hdr[4] = (len >> 16) & 0xFF;
    hdr[5] = (len >> 24) & 0xFF;
    if (!send_all(s, hdr, 6)) return false;
    if (w.size() > 0 && !send_all(s, w.data().data(), w.size())) return false;
    return true;
}

struct Frame {
    uint16_t opcode;
    std::vector<uint8_t> payload;
};

static bool recv_frame(sock_t s, Frame& f) {
    uint8_t hdr[6];
    if (!recv_all(s, hdr, 6)) return false;
    f.opcode = hdr[0] | (static_cast<uint16_t>(hdr[1]) << 8);
    uint32_t len = hdr[2]
                 | (static_cast<uint32_t>(hdr[3]) << 8)
                 | (static_cast<uint32_t>(hdr[4]) << 16)
                 | (static_cast<uint32_t>(hdr[5]) << 24);
    f.payload.resize(len);
    if (len > 0 && !recv_all(s, f.payload.data(), len)) return false;
    return true;
}

// ---------- main ----------

int main() {
    net_init();

    printf("[client] connecting to 127.0.0.1:9999 ...\n");

    sock_t s = socket(AF_INET, SOCK_STREAM, 0);
    if (s == SOCK_INVALID) {
        fprintf(stderr, "[client] socket() failed\n");
        return 1;
    }

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(9999);
    inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr);

    if (connect(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        fprintf(stderr, "[client] connect() failed\n");
        closesocket(s);
        return 1;
    }
    printf("[client] connected!\n\n");

    // ---- 1) Send UpdateConfig (@client -> server) ----
    {
        UpdateConfig pkt;
        pkt.id = 0xCAFEBABE;
        pkt.content.Size = 5;
        pkt.content.Data = {0x68, 0x65, 0x6c, 0x6c, 0x6f}; // "hello"
        pkt.content.Some = {1337, 42};

        ByteWriter w;
        pkt.write(w);
        printf("[client] -> UpdateConfig (id=0x%llX, %zu bytes)\n",
               (unsigned long long)pkt.id, w.size());
        assert(send_frame(s, static_cast<uint16_t>(Opcode::UpdateConfig), w));
    }

    // ---- 2) Receive UpdateConfigResp (@server -> client) ----
    {
        Frame f;
        assert(recv_frame(s, f));
        printf("[client] <- frame opcode=%d, %zu bytes\n", f.opcode, f.payload.size());

        ByteReader r(f.payload.data(), f.payload.size());
        client_handler_t handler;
        bool got = false;
        handler.on_UpdateConfigResp = [&](UpdateConfigResp& p) {
            printf("[client]    UpdateConfigResp: config_type=%d (expect CLOUD=2)\n",
                   static_cast<int>(p.config_type));
            assert(p.config_type == ConfigType::CLOUD);
            got = true;
        };
        dispatch_client(f.opcode, r, handler);
        assert(got);
        printf("[client]    PASS!\n\n");
    }

    // ---- 3) Send Ping (@both) ----
    {
        Ping pkt;
        ByteWriter w;
        pkt.write(w);
        printf("[client] -> Ping (%zu bytes)\n", w.size());
        assert(send_frame(s, static_cast<uint16_t>(Opcode::Ping), w));
    }

    // ---- 4) Receive Ping echo (@both) ----
    {
        Frame f;
        assert(recv_frame(s, f));
        printf("[client] <- Ping echo, opcode=%d, %zu bytes\n", f.opcode, f.payload.size());
        assert(f.opcode == static_cast<uint16_t>(Opcode::Ping));
        printf("[client]    PASS!\n\n");
    }

    // ---- 5) Send AnotherValveDetect (@both) ----
    {
        AnotherValveDetect pkt;
        pkt.AmountOfVMT = 128;
        pkt.MagicServerValue = 0xBEEF;

        ByteWriter w;
        pkt.write(w);
        printf("[client] -> AnotherValveDetect (%zu bytes)\n", w.size());
        assert(send_frame(s, static_cast<uint16_t>(Opcode::AnotherValveDetect), w));
    }

    // ---- 6) Receive UserInfoResp (@server -> client) with optional fields ----
    {
        Frame f;
        assert(recv_frame(s, f));
        printf("[client] <- frame opcode=%d, %zu bytes\n", f.opcode, f.payload.size());

        ByteReader r(f.payload.data(), f.payload.size());
        client_handler_t handler;
        bool got = false;
        handler.on_UserInfoResp = [&](UserInfoResp& p) {
            printf("[client]    UserInfoResp: id=%llu\n", (unsigned long long)p.id);
            printf("[client]    username.Data size=%zu\n", p.username.Data.size());
            printf("[client]    avatar_url has_value=%d (expect 0)\n", p.avatar_url.has_value());
            printf("[client]    expire_time has_value=%d (expect 1)\n", p.expire_time.has_value());
            if (p.expire_time.has_value()) {
                printf("[client]    expire_time=%llu (expect 1700000000)\n",
                       (unsigned long long)p.expire_time.value());
            }
            assert(p.id == 777);
            assert(!p.avatar_url.has_value());
            assert(p.expire_time.has_value());
            assert(p.expire_time.value() == 1700000000);
            got = true;
        };
        dispatch_client(f.opcode, r, handler);
        assert(got);
        printf("[client]    PASS!\n");
    }

    closesocket(s);
    net_cleanup();
    printf("\n[client] ALL TESTS PASSED\n");
    return 0;
}
