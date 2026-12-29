// Standalone serial witness for a single, networkless virtual machine.
package main

import (
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"os"
	"runtime"
	"time"
)

func stamp(buf []byte, token, epoch uint64) {
	for p := 0; p < len(buf); p += 16 {
		binary.LittleEndian.PutUint64(buf[p:], token)
		binary.LittleEndian.PutUint64(buf[p+8:], epoch)
	}
}

var workload string

func main() {
	runtime.GOMAXPROCS(1)
	id := uint64(time.Now().UnixNano())
	fmt.Printf("WITNESS_BOOT %016x %d\n", id, os.Getpid())
	const block = 1 << 20
	const slots = 8
	pattern := make([]byte, 2*slots*block)
	stamp(pattern, id, 0)
	reads := make([]byte, 240*block)
	for i := 0; i < 240; i++ {
		stamp(reads[i*block:(i+1)*block], id, uint64(5000+i))
	}
	var bulk []byte
	size := map[string]int{"448": 448, "128": 128}[workload]
	for tick := uint64(1); ; tick++ {
		index := (slots + int((tick-1)%slots)) * block
		stamp(pattern[index:index+block], id, tick)
		if tick == 17 && size > 0 {
			bulk = make([]byte, size*block)
			for i := 0; i < size; i++ {
				stamp(bulk[i*block:(i+1)*block], id, uint64(i+1))
			}
		}
		if bulk != nil {
			fmt.Printf("READS %d %x END\n", tick, sha256.Sum256(reads))
			fmt.Printf("PAYLOAD %d %d %x END\n", size, tick, sha256.Sum256(bulk))
		}
		sum := sha256.Sum256(pattern)
		fmt.Printf("WITNESS %016x %d %d %x END\n", id, os.Getpid(), tick, sum)
		time.Sleep(175 * time.Millisecond)
	}
}
