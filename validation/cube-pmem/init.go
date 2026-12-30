// Guest init for a single temporary virtio-pmem backing file with a test label.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"os"
	"runtime"
	"syscall"
	"time"
)

const header = "cube-pmem-temporary-backing-file"
const offset = 16 << 20

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func main() {
	if os.Getpid() != 1 {
		panic("run as guest init only")
	}
	if err := syscall.Mount("devtmpfs", "/dev", "devtmpfs", 0, ""); err != nil && err != syscall.EBUSY {
		panic(err)
	}
	var fd int
	var err error
	for attempt := 0; attempt < 150; attempt++ {
		fd, err = syscall.Open("/dev/pmem0", syscall.O_RDWR|syscall.O_DIRECT, 0)
		if err == nil {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	check(err)
	buf, err := syscall.Mmap(-1, 0, 4096, syscall.PROT_READ|syscall.PROT_WRITE, syscall.MAP_ANON|syscall.MAP_PRIVATE)
	check(err)
	n, err := syscall.Pread(fd, buf, 2<<20)
	check(err)
	if n != len(buf) || !bytes.Equal(buf[:len(header)], []byte(header)) {
		panic("temporary backing file label mismatch")
	}
	id := uint64(time.Now().UnixNano())
	fmt.Printf("GUEST_START %016x %d\n", id, runtime.NumCPU())
	for tick := uint64(1); ; tick++ {
		if tick > 1 {
			n, err = syscall.Pread(fd, buf, offset)
			check(err)
			if n != len(buf) || binary.LittleEndian.Uint64(buf) != id || binary.LittleEndian.Uint64(buf[8:]) != tick-1 {
				panic("last device write did not survive")
			}
		}
		for i := 0; i < len(buf); i += 16 {
			binary.LittleEndian.PutUint64(buf[i:], id)
			binary.LittleEndian.PutUint64(buf[i+8:], tick)
		}
		n, err = syscall.Pwrite(fd, buf, offset)
		check(err)
		if n != len(buf) {
			panic("short pmem write")
		}
		fmt.Printf("DEVICE %016x %d %d %d %x END\n", id, os.Getpid(), runtime.NumCPU(), tick, sha256.Sum256(buf))
		time.Sleep(400 * time.Millisecond)
	}
}
