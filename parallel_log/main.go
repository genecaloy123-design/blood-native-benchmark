package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
)

type event struct {
	Service string `json:"service"`
	Status  uint64 `json:"status"`
	Bytes   uint64 `json:"bytes"`
	Message string `json:"message"`
}

type stats struct{ count, total uint64 }
type totals map[string]stats

func (t totals) add(service string, s stats) {
	old := t[service]
	t[service] = stats{old.count + s.count, old.total + s.total}
}

func worker(dir string, id, n int) totals {
	t := make(totals)
	for i := id; i < 16; i += n {
		data, err := os.ReadFile(filepath.Join(dir, strconv.Itoa(i)+".ndjson"))
		if err != nil {
			panic(err)
		}
		for len(data) > 0 {
			var line []byte
			line, data, _ = bytes.Cut(data, []byte{'\n'})
			var e event
			if err := json.Unmarshal(line, &e); err != nil {
				panic(err)
			}
			if e.Status >= 500 && e.Status < 600 {
				t.add(e.Service, stats{1, e.Bytes})
			}
		}
	}
	return t
}

func main() {
	if len(os.Args) != 4 {
		os.Exit(2)
	}
	n, err := strconv.Atoi(os.Args[3])
	if err != nil || (n != 1 && n != 2 && n != 4) {
		os.Exit(2)
	}
	runtime.GOMAXPROCS(n)
	parts := make([]totals, n)
	var wg sync.WaitGroup
	wg.Add(n)
	for i := 0; i < n; i++ {
		go func(id int) {
			defer wg.Done()
			parts[id] = worker(os.Args[1], id, n)
		}(i)
	}
	wg.Wait()
	sums := make(totals)
	for _, part := range parts {
		for k, v := range part {
			sums.add(k, v)
		}
	}
	keys := make([]string, 0, len(sums))
	for k := range sums {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var out strings.Builder
	for _, k := range keys {
		s := sums[k]
		fmt.Fprintf(&out, "%s\t%d\t%d\n", k, s.count, s.total)
	}
	if err := os.WriteFile(os.Args[2], []byte(out.String()), 0644); err != nil {
		panic(err)
	}
}
