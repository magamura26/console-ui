// Package main exercises every state of the Go definition.
//go:build linux || darwin
package main

import (
	"fmt"
	"os"
	str "strings"
)

//go:generate stringer -type=Color
/* a block comment
   over two lines */
const (
	Red   = iota
	Green // trailing comment
	Blue
	Mask  = 0xFF_FF | 0b1010 | 0o17 | 017
)

type Server struct {
	Addr    string `json:"addr,omitempty"`
	Port    int    `json:"port"`
	handler func(w Writer, r *Request) error
}

type Handler interface {
	Serve(string) error
}

var (
	pi     = 3.14159
	small  = .5e-3
	big    = 1_000_000
	hexf   = 0x1p-2
	cplx   = 3i
	ch     = make(chan int, 4)
)

func (s *Server) Listen(port int) (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = fmt.Errorf("panic: %v", r)
		}
	}()
	msg := "port %d, %5.2f%% done, %s|%-8s|%x\n"
	esc := "tab\t quote\" unicodeé hex\x41 octal\101 bad\q"
	r1, r2, r3 := 'a', '\n', '\''
	r4, r5 := '\x41', 'é'
	raw := `raw string with "quotes" and \n
second line %d verbs
third line`
	fmt.Printf(msg, port, 99.5, str.ToUpper("ok"))
	_, _ = esc, raw
	return nil
}

func main() {
	s := &Server{Addr: "localhost", Port: 8080}
	nums := []int{1, 2, 3}
	total := 0
	for i, n := range nums {
		switch {
		case n%2 == 0:
			total += n
		default:
			total -= i
		}
	}
	go func(x int) { ch <- x }(total)
	select {
	case v := <-ch:
		fmt.Println(len(nums), cap(nums), float64(v), string(rune(v)))
	default:
	}
	if err := s.Listen(80); err != nil {
		os.Exit(1)
	}
	var f func(...int) bool
	_ = f
	m := map[string][]byte{"a": nil}
	delete(m, "a")
	goto end
end:
	println(true, false, nil)
}
