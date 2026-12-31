use axum::{
    body::Bytes,
    extract::{DefaultBodyLimit, State},
    http::{header, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
    Router,
};
use serde::Serialize;
use serde_json::Value;
use std::{
    cmp::Reverse,
    collections::{BinaryHeap, HashMap},
    env,
    error::Error,
    fs::{self, File},
    io::{BufWriter, Write},
    sync::Arc,
    time::Instant,
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn aggregate(input: &str, output: &str) -> Result<()> {
    let mut reader = csv::Reader::from_path(input)?;
    let mut row = csv::StringRecord::new();
    let mut totals = HashMap::<String, i64>::new();
    while reader.read_record(&mut row)? {
        let amount = row[1].parse::<i64>()?;
        if let Some(total) = totals.get_mut(&row[0]) {
            *total += amount;
        } else {
            totals.insert(row[0].to_owned(), amount);
        }
    }
    let mut groups: Vec<_> = totals.into_iter().collect();
    groups.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    let mut writer = BufWriter::new(File::create(output)?);
    for (group, total) in groups {
        writeln!(writer, "{group}\t{total}")?;
    }
    writer.flush()?;
    Ok(())
}

struct Graph {
    offsets: Vec<usize>,
    targets: Vec<usize>,
    weights: Vec<u64>,
}

impl Graph {
    fn load(input: &str) -> Result<(Self, Vec<usize>)> {
        let text = fs::read_to_string(input)?;
        let mut fields = text.split_ascii_whitespace();
        let mut next = || -> Result<usize> {
            Ok(fields.next().ok_or("truncated graph")?.parse()?)
        };
        let (n, m, k) = (next()?, next()?, next()?);
        let mut offsets = vec![0; n + 1];
        let mut targets = Vec::with_capacity(m);
        let mut weights = Vec::with_capacity(m);
        // Input edges are already grouped by vertex.
        for _ in 0..m {
            offsets[next()? + 1] += 1;
            targets.push(next()?);
            weights.push(next()? as u64);
        }
        for v in 0..n {
            offsets[v + 1] += offsets[v];
        }
        let sources = (0..k).map(|_| next()).collect::<Result<Vec<_>>>()?;
        Ok((Self { offsets, targets, weights }, sources))
    }

    fn shortest_paths(&self, source: usize) -> Vec<u64> {
        let mut dist = vec![u64::MAX; self.offsets.len() - 1];
        dist[source] = 0;
        let mut heap = BinaryHeap::new();
        heap.push(Reverse((0, source)));
        while let Some(Reverse((distance, v))) = heap.pop() {
            if distance != dist[v] {
                continue;
            }
            for i in self.offsets[v]..self.offsets[v + 1] {
                let target = self.targets[i];
                let candidate = distance + self.weights[i];
                if candidate < dist[target] {
                    dist[target] = candidate;
                    heap.push(Reverse((candidate, target)));
                }
            }
        }
        dist
    }
}

fn run_graph(input: &str, output: &str, timing: &str) -> Result<()> {
    let (graph, sources) = Graph::load(input)?;
    let start = Instant::now();
    let results: Vec<_> = sources.iter().map(|&s| graph.shortest_paths(s)).collect();
    let elapsed = start.elapsed().as_nanos();

    let mut writer = BufWriter::new(File::create(output)?);
    for row in results {
        for (i, distance) in row.into_iter().enumerate() {
            if i != 0 {
                writer.write_all(b" ")?;
            }
            if distance == u64::MAX {
                writer.write_all(b"-1")?;
            } else {
                write!(writer, "{distance}")?;
            }
        }
        writeln!(writer)?;
    }
    writer.flush()?;
    fs::write(timing, elapsed.to_string())?;
    Ok(())
}

#[derive(Serialize)]
struct Record {
    id: usize,
    name: String,
    value: usize,
}

fn json(status: StatusCode, value: impl Serialize) -> Response {
    let body = serde_json::to_vec(&value).expect("serializable lookup response");
    (status, [(header::CONTENT_TYPE, "application/json")], body).into_response()
}

async fn lookup(
    State(records): State<Arc<[Record]>>,
    method: Method,
    uri: Uri,
    body: Bytes,
) -> Response {
    if method != Method::POST {
        return StatusCode::NOT_IMPLEMENTED.into_response();
    }
    let missing = || json(StatusCode::NOT_FOUND, serde_json::json!({"error": "not found"}));
    if uri != "/lookup" {
        return missing();
    }
    if let Ok(request) = serde_json::from_slice::<Value>(&body) {
        if let Some(Value::Number(id)) = request.get("id") {
            if let Some(index) = id.as_u64() {
                return match records.get(index as usize) {
                    Some(record) => json(StatusCode::OK, record),
                    None => missing(),
                };
            }
            // Negative and arbitrarily large integers are valid IDs outside the table.
            if !id.as_str().contains(['.', 'e', 'E']) {
                return missing();
            }
        }
    }
    json(StatusCode::BAD_REQUEST, serde_json::json!({"error": "invalid request"}))
}

fn serve(bind: &str, port: &str) -> Result<()> {
    let port = port.parse::<u16>()?;
    let records: Arc<[Record]> = (0..4096)
        .map(|id| Record {
            id,
            name: format!("record-{id}"),
            value: id * 17 % 1009,
        })
        .collect();
    let app = Router::new()
        .fallback(lookup)
        .layer(DefaultBodyLimit::disable())
        .with_state(records);
    tokio::runtime::Runtime::new()?.block_on(async {
        let listener = tokio::net::TcpListener::bind((bind, port)).await?;
        axum::serve(listener, app).await
    })?;
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    match args.as_slice() {
        [cmd, input, output] if cmd == "csv" => aggregate(input, output),
        [cmd, input, output, timing] if cmd == "graph" => run_graph(input, output, timing),
        [cmd, bind, port] if cmd == "http" => serve(bind, port),
        _ => Err("usage: rust-bench csv INPUT OUTPUT | graph INPUT OUTPUT TIMING | http BIND PORT".into()),
    }
}
