package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"os"

	"nemesis-server/protocol"
)

// Wire frame: [2B opcode LE][4B payload_len LE][payload]

func readFrame(conn net.Conn) (uint16, []byte, error) {
	var hdr [6]byte
	if _, err := io.ReadFull(conn, hdr[:]); err != nil {
		return 0, nil, err
	}
	opcode := binary.LittleEndian.Uint16(hdr[:2])
	length := binary.LittleEndian.Uint32(hdr[2:6])
	payload := make([]byte, length)
	if _, err := io.ReadFull(conn, payload); err != nil {
		return 0, nil, err
	}
	return opcode, payload, nil
}

func writeFrame(conn net.Conn, opcode uint16, w *protocol.Writer) error {
	var hdr [6]byte
	binary.LittleEndian.PutUint16(hdr[:2], opcode)
	binary.LittleEndian.PutUint32(hdr[2:6], uint32(w.Len()))
	if _, err := conn.Write(hdr[:]); err != nil {
		return err
	}
	if _, err := conn.Write(w.Bytes()); err != nil {
		return err
	}
	return nil
}

// ---------- Handler ----------

type handler struct {
	conn net.Conn
}

func (h *handler) HandleBase(p *protocol.Base) {
	fmt.Printf("[server] Base: someField=%d\n", p.SomeField)
}

func (h *handler) HandleUpdateConfig(p *protocol.UpdateConfig) {
	fmt.Printf("[server] UpdateConfig: id=0x%X, content.Size=%d, content.Data=%v, content.Some=%v\n",
		p.Id, p.Content.Size, p.Content.Data, p.Content.Some)

	// Reply with UpdateConfigResp
	resp := protocol.UpdateConfigResp{ConfigType: protocol.ConfigTypeCLOUD}
	w := protocol.NewWriter()
	resp.Write(w)
	if err := writeFrame(h.conn, protocol.OpcodeUpdateConfigResp, w); err != nil {
		fmt.Fprintf(os.Stderr, "[server] write error: %v\n", err)
	}
	fmt.Println("[server] -> sent UpdateConfigResp (CLOUD)")
}

func (h *handler) HandlePing(p *protocol.Ping) {
	fmt.Println("[server] Ping!")
	// Echo back
	w := protocol.NewWriter()
	p.Write(w)
	writeFrame(h.conn, protocol.OpcodePing, w)
	fmt.Println("[server] -> sent Ping back")
}

func (h *handler) HandleAnotherValveDetect(p *protocol.AnotherValveDetect) {
	fmt.Printf("[server] AnotherValveDetect: AmountOfVMT=%d MagicServerValue=%d\n",
		p.AmountOfVMT, p.MagicServerValue)
}

func (h *handler) HandleFinalPacket(p *protocol.FinalPacket) {
	fmt.Printf("[server] FinalPacket: SomeMagicValue=%d, MySlice=%v\n",
		p.SomeMagicValue, p.MySlice)
}

func main() {
	ln, err := net.Listen("tcp", "127.0.0.1:9999")
	if err != nil {
		fmt.Fprintf(os.Stderr, "listen error: %v\n", err)
		os.Exit(1)
	}
	fmt.Println("[server] listening on :9999")

	conn, err := ln.Accept()
	if err != nil {
		fmt.Fprintf(os.Stderr, "accept error: %v\n", err)
		os.Exit(1)
	}
	defer conn.Close()
	fmt.Printf("[server] client connected: %s\n", conn.RemoteAddr())

	h := &handler{conn: conn}

	// Read 3 frames from client: UpdateConfig, Ping, AnotherValveDetect
	for i := 0; i < 3; i++ {
		opcode, payload, err := readFrame(conn)
		if err != nil {
			fmt.Fprintf(os.Stderr, "[server] read error: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("[server] frame %d: opcode=%d, %d bytes\n", i+1, opcode, len(payload))

		r := protocol.NewReader(payload)
		if err := protocol.DispatchServer(opcode, r, h); err != nil {
			fmt.Fprintf(os.Stderr, "[server] dispatch error: %v\n", err)
			os.Exit(1)
		}
	}

	// Server sends UserInfoResp (server -> client) with optional fields
	expire := uint64(1700000000)
	userInfo := protocol.UserInfoResp{
		Id:         777,
		Username:   protocol.MyString{Size: 4, Data: []uint8{0x74, 0x65, 0x73, 0x74}, Some: [2]uint16{0, 0}},
		AvatarUrl:  nil,       // optional: absent
		ExpireTime: &expire,   // optional: present
	}
	w := protocol.NewWriter()
	userInfo.Write(w)
	if err := writeFrame(conn, protocol.OpcodeUserInfoResp, w); err != nil {
		fmt.Fprintf(os.Stderr, "[server] write error: %v\n", err)
		os.Exit(1)
	}
	fmt.Println("[server] -> sent UserInfoResp (avatar=nil, expire=1700000000)")

	fmt.Println("\n[server] ALL DONE")
}
