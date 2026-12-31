package main

import (
	"bufio"
	"container/heap"
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"
)

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}

func aggregate(input, output string) {
	f, err := os.Open(input)
	check(err)
	defer f.Close()
	reader := csv.NewReader(f)
	reader.ReuseRecord = true
	_, err = reader.Read() // group,amount,description
	check(err)
	totals := make(map[string]int64)
	for {
		row, err := reader.Read()
		if err == io.EOF {
			break
		}
		check(err)
		amount, err := strconv.ParseInt(row[1], 10, 64)
		check(err)
		totals[row[0]] += amount
	}
	groups := make([]string, 0, len(totals))
	for group := range totals {
		groups = append(groups, group)
	}
	sort.Strings(groups)
	out, err := os.Create(output)
	check(err)
	w := bufio.NewWriter(out)
	for _, group := range groups {
		fmt.Fprintf(w, "%s\t%d\n", group, totals[group])
	}
	check(w.Flush())
	check(out.Close())
}

type graph struct {
	offsets, targets, weights []uint64
}

type entry struct{ distance, vertex uint64 }
type queue []entry

func (q queue) Len() int { return len(q) }
func (q queue) Less(i, j int) bool {
	if q[i].distance == q[j].distance {
		return q[i].vertex < q[j].vertex
	}
	return q[i].distance < q[j].distance
}
func (q queue) Swap(i, j int) { q[i], q[j] = q[j], q[i] }
func (q *queue) Push(v any)   { *q = append(*q, v.(entry)) }
func (q *queue) Pop() any {
	last := len(*q) - 1
	item := (*q)[last]
	*q = (*q)[:last]
	return item
}

const unreachable = ^uint64(0)

func (g graph) shortestPaths(source uint64) []uint64 {
	dist := make([]uint64, len(g.offsets)-1)
	for i := range dist {
		dist[i] = unreachable
	}
	dist[source] = 0
	q := queue{{0, source}}
	for len(q) > 0 {
		item := heap.Pop(&q).(entry)
		v := item.vertex
		if item.distance != dist[v] {
			continue
		}
		for i := g.offsets[v]; i < g.offsets[v+1]; i++ {
			target := g.targets[i]
			candidate := item.distance + g.weights[i]
			if candidate < dist[target] {
				dist[target] = candidate
				heap.Push(&q, entry{candidate, target})
			}
		}
	}
	return dist
}

func runGraph(input, output, timing string) {
	f, err := os.Open(input)
	check(err)
	reader := bufio.NewReader(f)
	var n, m, k int
	_, err = fmt.Fscan(reader, &n, &m, &k)
	check(err)
	g := graph{make([]uint64, n+1), make([]uint64, m), make([]uint64, m)}
	// Input edges are already grouped by vertex.
	for i := range m {
		var v uint64
		_, err = fmt.Fscan(reader, &v, &g.targets[i], &g.weights[i])
		check(err)
		g.offsets[v+1]++
	}
	sources := make([]uint64, k)
	for i := range sources {
		_, err = fmt.Fscan(reader, &sources[i])
		check(err)
	}
	check(f.Close())
	for v := range n {
		g.offsets[v+1] += g.offsets[v]
	}

	start := time.Now()
	results := make([][]uint64, k)
	for i, s := range sources {
		results[i] = g.shortestPaths(s)
	}
	elapsed := time.Since(start).Nanoseconds()

	out, err := os.Create(output)
	check(err)
	w := bufio.NewWriter(out)
	for _, row := range results {
		for i, d := range row {
			if i > 0 {
				w.WriteByte(' ')
			}
			if d == unreachable {
				w.WriteString("-1")
			} else {
				fmt.Fprint(w, d)
			}
		}
		w.WriteByte('\n')
	}
	check(w.Flush())
	check(out.Close())
	check(os.WriteFile(timing, []byte(strconv.FormatInt(elapsed, 10)), 0644))
}

type record struct {
	ID    int    `json:"id"`
	Name  string `json:"name"`
	Value int    `json:"value"`
}

var invalid = map[string]string{"error": "invalid request"}
var missing = map[string]string{"error": "not found"}

func lookup(uri string, body []byte, records []record) (int, any) {
	if uri != "/lookup" {
		return 404, missing
	}
	var request map[string]json.RawMessage
	if json.Unmarshal(body, &request) != nil {
		return 400, invalid
	}
	id := string(request["id"])
	if id == "" || strings.ContainsAny(id, ".eE") || (id[0] != '-' && (id[0] < '0' || id[0] > '9')) {
		return 400, invalid
	}
	index, err := strconv.ParseInt(id, 10, 64)
	if err != nil || index < 0 || index >= int64(len(records)) {
		return 404, missing
	}
	return 200, records[index]
}

func serve(bind, port string) {
	records := make([]record, 4096)
	for i := range records {
		records[i] = record{i, fmt.Sprintf("record-%d", i), i * 17 % 1009}
	}
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.WriteHeader(http.StatusNotImplemented)
			return
		}
		body, err := io.ReadAll(r.Body)
		if err != nil {
			body = nil
		}
		status, result := lookup(r.RequestURI, body, records)
		data, err := json.Marshal(result)
		if err != nil {
			w.WriteHeader(500)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Length", strconv.Itoa(len(data)))
		w.WriteHeader(status)
		w.Write(data)
	})
	check(http.ListenAndServe(net.JoinHostPort(bind, port), handler))
}

func main() {
	args := os.Args[1:]
	switch {
	case len(args) == 3 && args[0] == "csv":
		aggregate(args[1], args[2])
	case len(args) == 4 && args[0] == "graph":
		runGraph(args[1], args[2], args[3])
	case len(args) == 3 && args[0] == "http":
		serve(args[1], args[2])
	default:
		log.Fatal("usage: go-bench csv INPUT OUTPUT | graph INPUT OUTPUT TIMING | http BIND PORT")
	}
}
