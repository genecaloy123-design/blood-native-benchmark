use serde::Deserialize;
use std::{collections::HashMap, env, fmt::Write, fs, path::Path, thread};

#[derive(Deserialize)]
struct Event {
    service: String,
    status: u64,
    bytes: u64,
    #[serde(rename = "message")]
    _message: String,
}

type Totals = HashMap<String, (u64, u64)>;

fn worker(dir: &Path, id: usize, n: usize) -> Totals {
    let mut sums = Totals::new();
    for i in (id..16).step_by(n) {
        let data = fs::read_to_string(dir.join(format!("{i}.ndjson"))).unwrap();
        for line in data.lines() {
            let event: Event = serde_json::from_str(line).unwrap();
            if (500..600).contains(&event.status) {
                let entry = sums.entry(event.service).or_default();
                entry.0 += 1;
                entry.1 += event.bytes;
            }
        }
    }
    sums
}

fn main() {
    let args: Vec<_> = env::args().collect();
    assert_eq!(args.len(), 4);
    let dir = Path::new(&args[1]);
    let n: usize = args[3].parse().unwrap();
    assert!(matches!(n, 1 | 2 | 4));
    let parts = thread::scope(|scope| {
        let handles: Vec<_> = (0..n)
            .map(|id| scope.spawn(move || worker(dir, id, n)))
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect::<Vec<_>>()
    });
    let mut sums = Totals::new();
    for part in parts {
        for (key, (count, total)) in part {
            let entry = sums.entry(key).or_default();
            entry.0 += count;
            entry.1 += total;
        }
    }
    let mut rows: Vec<_> = sums.into_iter().collect();
    rows.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    let mut out = String::new();
    for (key, (count, total)) in rows {
        writeln!(out, "{key}\t{count}\t{total}").unwrap();
    }
    fs::write(&args[2], out).unwrap();
}
