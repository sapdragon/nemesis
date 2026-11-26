package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"os"
	"time"

	"nemesis-test/protocol"
)

// ---------------------------------------------------------------------------
// Test 1: round-trip serialization
// ---------------------------------------------------------------------------

func testRoundTrip() {
	fmt.Println("=== Test: Round-trip serialization ===")

	// -- UpdateConfig (client -> server) --
	orig := protocol.UpdateConfig{
		Id: 0xDEADBEEF,
		Content: protocol.MyString{
			Size: 5,
			Data: []uint8{0x68, 0x65, 0x6c, 0x6c, 0x6f}, // "hello"
			Some: [2]uint16{1337, 42},
		},
	}

	w := protocol.NewWriter()
	orig.Write(w)
	fmt.Printf("  Serialized UpdateConfig: %d bytes\n", w.Len())

	r := protocol.NewReader(w.Bytes())
	var decoded protocol.UpdateConfig
	if err := decoded.Read(r); err != nil {
		fail("  FAIL: Read error: %v", err)
	}

	assert(orig.Id == decoded.Id, "Id mismatch: %d != %d", orig.Id, decoded.Id)
	assert(orig.Content.Size == decoded.Content.Size,
		"Content.Size mismatch: %d != %d", orig.Content.Size, decoded.Content.Size)
	assert(len(orig.Content.Data) == len(decoded.Content.Data),
		"Content.Data length mismatch: %d != %d", len(orig.Content.Data), len(decoded.Content.Data))
	for i := range orig.Content.Data {
		assert(orig.Content.Data[i] == decoded.Content.Data[i],
			"Content.Data[%d] mismatch", i)
	}
	assert(orig.Content.Some == decoded.Content.Some,
		"Content.Some mismatch: %v != %v", orig.Content.Some, decoded.Content.Some)
	fmt.Println("  PASS: UpdateConfig round-trip")

	// -- UpdateConfigResp (server -> client) --
	origResp := protocol.UpdateConfigResp{
		ConfigType: protocol.ConfigTypeSHARED,
	}
	w.Reset()
	origResp.Write(w)
	fmt.Printf("  Serialized UpdateConfigResp: %d bytes\n", w.Len())

	r = protocol.NewReader(w.Bytes())
	var decodedResp protocol.UpdateConfigResp
	if err := decodedResp.Read(r); err != nil {
		fail("  FAIL: Read error: %v", err)
	}
	assert(origResp.ConfigType == decodedResp.ConfigType,
		"ConfigType mismatch: %d != %d", origResp.ConfigType, decodedResp.ConfigType)
	fmt.Println("  PASS: UpdateConfigResp round-trip")

	// -- UserInfoResp with optional fields --
	expire := uint64(1700000000)
	origUser := protocol.UserInfoResp{
		Id: 42,
		Username: protocol.MyString{Size: 4, Data: []uint8{0x74, 0x65, 0x73, 0x74}},
		AvatarUrl:  nil,        // no avatar
		ExpireTime: &expire,    // has expiry
	}
	w.Reset()
	origUser.Write(w)
	fmt.Printf("  Serialized UserInfoResp: %d bytes\n", w.Len())

	r = protocol.NewReader(w.Bytes())
	var decodedUser protocol.UserInfoResp
	if err := decodedUser.Read(r); err != nil {
		fail("  FAIL: Read error: %v", err)
	}
	assert(origUser.Id == decodedUser.Id, "Id mismatch")
	assert(decodedUser.AvatarUrl == nil, "AvatarUrl should be nil")
	assert(decodedUser.ExpireTime != nil, "ExpireTime should not be nil")
	assert(*decodedUser.ExpireTime == expire, "ExpireTime value mismatch")
	fmt.Println("  PASS: UserInfoResp round-trip (optional fields)")

	// -- Ping (empty packet) --
	w.Reset()
	ping := protocol.Ping{}
	ping.Write(w)
	assert(w.Len() == 0, "Ping should serialize to 0 bytes, got %d", w.Len())
	r = protocol.NewReader(w.Bytes())
	var decodedPing protocol.Ping
	if err := decodedPing.Read(r); err != nil {
		fail("  FAIL: Read error: %v", err)
	}
	fmt.Println("  PASS: Ping round-trip (empty)")
}

// ---------------------------------------------------------------------------
// Test 2: dispatch table
// ---------------------------------------------------------------------------

type testServerHandler struct {
	gotUpdateConfig *protocol.UpdateConfig
	gotPing         bool
}

func (h *testServerHandler) HandleBase(p *protocol.Base)                       {}
func (h *testServerHandler) HandleUpdateConfig(p *protocol.UpdateConfig)       { h.gotUpdateConfig = p }
func (h *testServerHandler) HandlePing(p *protocol.Ping)                       { h.gotPing = true }
func (h *testServerHandler) HandleAnotherValveDetect(p *protocol.AnotherValveDetect) {}
func (h *testServerHandler) HandleFinalPacket(p *protocol.FinalPacket)         {}

type testClientHandler struct {
	gotResp *protocol.UpdateConfigResp
}

func (h *testClientHandler) HandleBase(p *protocol.Base)                             {}
func (h *testClientHandler) HandleUpdateConfigResp(p *protocol.UpdateConfigResp)     { h.gotResp = p }
func (h *testClientHandler) HandlePing(p *protocol.Ping)                             {}
func (h *testClientHandler) HandleUserInfoResp(p *protocol.UserInfoResp)             {}
func (h *testClientHandler) HandleAnotherValveDetect(p *protocol.AnotherValveDetect) {}

func testDispatch() {
	fmt.Println("\n=== Test: Dispatch tables ===")

	// Client sends UpdateConfig -> server dispatches
	pkt := protocol.UpdateConfig{Id: 99}
	w := protocol.NewWriter()
	pkt.Write(w)

	r := protocol.NewReader(w.Bytes())
	handler := &testServerHandler{}
	err := protocol.DispatchServer(protocol.OpcodeUpdateConfig, r, handler)
	assert(err == nil, "DispatchServer error: %v", err)
	assert(handler.gotUpdateConfig != nil, "Handler didn't receive UpdateConfig")
	assert(handler.gotUpdateConfig.Id == 99, "Id mismatch in dispatched packet")
	fmt.Println("  PASS: DispatchServer(UpdateConfig)")

	// Server sends UpdateConfigResp -> client dispatches
	resp := protocol.UpdateConfigResp{ConfigType: protocol.ConfigTypeCLOUD}
	w.Reset()
	resp.Write(w)

	r = protocol.NewReader(w.Bytes())
	clientHandler := &testClientHandler{}
	err = protocol.DispatchClient(protocol.OpcodeUpdateConfigResp, r, clientHandler)
	assert(err == nil, "DispatchClient error: %v", err)
	assert(clientHandler.gotResp != nil, "Handler didn't receive UpdateConfigResp")
	assert(clientHandler.gotResp.ConfigType == protocol.ConfigTypeCLOUD, "ConfigType mismatch")
	fmt.Println("  PASS: DispatchClient(UpdateConfigResp)")

	// Unknown opcode should error
	r = protocol.NewReader(nil)
	err = protocol.DispatchServer(65535, r, handler)
	assert(err != nil, "Expected error for unknown opcode")
	fmt.Println("  PASS: Unknown opcode returns error")
}

// ---------------------------------------------------------------------------
// Test 3: TCP client/server
// ---------------------------------------------------------------------------

func testTCP() {
	fmt.Println("\n=== Test: TCP client/server ===")

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		fail("Listen error: %v", err)
	}
	addr := ln.Addr().String()
	fmt.Printf("  Server listening on %s\n", addr)

	done := make(chan bool, 1)

	// --- Server goroutine ---
	go func() {
		defer ln.Close()
		conn, err := ln.Accept()
		if err != nil {
			fmt.Printf("  Server accept error: %v\n", err)
			done <- false
			return
		}
		defer conn.Close()

		// Read frame: [2 bytes opcode][4 bytes length][payload]
		var header [6]byte
		if _, err := io.ReadFull(conn, header[:]); err != nil {
			fmt.Printf("  Server read header error: %v\n", err)
			done <- false
			return
		}
		opcode := binary.LittleEndian.Uint16(header[:2])
		length := binary.LittleEndian.Uint32(header[2:6])
		payload := make([]byte, length)
		if _, err := io.ReadFull(conn, payload); err != nil {
			fmt.Printf("  Server read payload error: %v\n", err)
			done <- false
			return
		}

		fmt.Printf("  Server received opcode=%d, %d bytes payload\n", opcode, length)

		// Dispatch
		r := protocol.NewReader(payload)
		handler := &testServerHandler{}
		if err := protocol.DispatchServer(opcode, r, handler); err != nil {
			fmt.Printf("  Server dispatch error: %v\n", err)
			done <- false
			return
		}

		if handler.gotUpdateConfig == nil || handler.gotUpdateConfig.Id != 0xCAFE {
			fmt.Println("  Server: FAIL - wrong data")
			done <- false
			return
		}
		fmt.Printf("  Server: dispatched UpdateConfig, id=0x%X\n", handler.gotUpdateConfig.Id)

		// Send response back
		resp := protocol.UpdateConfigResp{ConfigType: protocol.ConfigTypeCLOUD}
		w := protocol.NewWriter()
		resp.Write(w)

		var respHeader [6]byte
		binary.LittleEndian.PutUint16(respHeader[:2], protocol.OpcodeUpdateConfigResp)
		binary.LittleEndian.PutUint32(respHeader[2:6], uint32(w.Len()))
		conn.Write(respHeader[:])
		conn.Write(w.Bytes())
		fmt.Println("  Server: sent UpdateConfigResp")

		done <- true
	}()

	// --- Client ---
	time.Sleep(50 * time.Millisecond)
	conn, err := net.Dial("tcp", addr)
	if err != nil {
		fail("Client dial error: %v", err)
	}
	defer conn.Close()

	// Send UpdateConfig
	pkt := protocol.UpdateConfig{
		Id: 0xCAFE,
		Content: protocol.MyString{
			Size: 3,
			Data: []uint8{0x41, 0x42, 0x43},
			Some: [2]uint16{10, 20},
		},
	}
	w := protocol.NewWriter()
	pkt.Write(w)

	var header [6]byte
	binary.LittleEndian.PutUint16(header[:2], protocol.OpcodeUpdateConfig)
	binary.LittleEndian.PutUint32(header[2:6], uint32(w.Len()))
	conn.Write(header[:])
	conn.Write(w.Bytes())
	fmt.Println("  Client: sent UpdateConfig")

	// Read response
	if _, err := io.ReadFull(conn, header[:]); err != nil {
		fail("Client read header error: %v", err)
	}
	opcode := binary.LittleEndian.Uint16(header[:2])
	length := binary.LittleEndian.Uint32(header[2:6])
	payload := make([]byte, length)
	if _, err := io.ReadFull(conn, payload); err != nil {
		fail("Client read payload error: %v", err)
	}

	r := protocol.NewReader(payload)
	clientHandler := &testClientHandler{}
	if err := protocol.DispatchClient(opcode, r, clientHandler); err != nil {
		fail("Client dispatch error: %v", err)
	}
	assert(clientHandler.gotResp != nil, "Client didn't get response")
	assert(clientHandler.gotResp.ConfigType == protocol.ConfigTypeCLOUD,
		"Wrong config type: %d", clientHandler.gotResp.ConfigType)
	fmt.Println("  Client: received UpdateConfigResp, ConfigType=CLOUD")

	serverOk := <-done
	assert(serverOk, "Server reported failure")
	fmt.Println("  PASS: TCP round-trip")
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

func assert(cond bool, format string, args ...interface{}) {
	if !cond {
		fail("ASSERT FAILED: "+format, args...)
	}
}

func fail(format string, args ...interface{}) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

func main() {
	testRoundTrip()
	testDispatch()
	testTCP()

	fmt.Println("\n=== ALL TESTS PASSED ===")
}
