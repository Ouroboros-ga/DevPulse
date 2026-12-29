use anyhow::{ensure, Context, Result};
use serde::{de::DeserializeOwned, Serialize};
use std::{
    collections::VecDeque,
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Read, Write},
    path::{Path, PathBuf},
};
use windows::Win32::Storage::Compression::*;

const LIMIT: usize = 32 * 1024 * 1024;

// One independent Windows XPRESS-Huffman frame per snapshot. Prefix with the
// compressed and original sizes, so a torn last frame cannot invalidate earlier ones.
fn pack(raw: &[u8]) -> Result<Vec<u8>> {
    ensure!(raw.len() <= LIMIT, "snapshot too large");
    let mut out = vec![0; raw.len() * 2 + 65536 + 8];
    let mut n = 0;
    unsafe {
        let mut h = COMPRESSOR_HANDLE::default();
        CreateCompressor(COMPRESS_ALGORITHM_XPRESS_HUFF, None, &mut h)?;
        let ok = Compress(
            h,
            Some(raw.as_ptr().cast()),
            raw.len(),
            Some(out[8..].as_mut_ptr().cast()),
            out.len() - 8,
            &mut n,
        );
        CloseCompressor(h)?;
        ok?;
    }
    out[..4].copy_from_slice(&(n as u32).to_le_bytes());
    out[4..8].copy_from_slice(&(raw.len() as u32).to_le_bytes());
    out.truncate(n + 8);
    Ok(out)
}

fn unpack(r: &mut impl Read) -> Result<Vec<u8>> {
    let mut header = [0; 8];
    r.read_exact(&mut header)?;
    let n = u32::from_le_bytes(header[..4].try_into()?) as usize;
    let size = u32::from_le_bytes(header[4..].try_into()?) as usize;
    ensure!(
        n > 0 && n <= LIMIT * 2 + 65536 && size > 0 && size <= LIMIT,
        "invalid snapshot frame"
    );
    let mut data = vec![0; n];
    r.read_exact(&mut data)?;
    let mut raw = vec![0; size];
    let mut actual = 0;
    unsafe {
        let mut h = DECOMPRESSOR_HANDLE::default();
        CreateDecompressor(COMPRESS_ALGORITHM_XPRESS_HUFF, None, &mut h)?;
        let ok = Decompress(
            h,
            Some(data.as_ptr().cast()),
            n,
            Some(raw.as_mut_ptr().cast()),
            size,
            Some(&mut actual),
        );
        CloseDecompressor(h)?;
        ok?;
    }
    ensure!(actual == size, "invalid data length");
    Ok(raw)
}

pub struct Journal {
    path: PathBuf,
    file: Option<File>,
    sealed: VecDeque<(PathBuf, u64)>,
    budget: u64,
    active: u64,
    seq: u64,
    pub written: u64,
}
impl Journal {
    pub fn new(dir: &Path, name: &str, budget: u64) -> Result<Self> {
        let path = dir.join(name);
        let file =
            Some(File::create_new(&path).with_context(|| format!("create {}", path.display()))?);
        Ok(Self {
            path,
            file,
            sealed: VecDeque::new(),
            budget,
            active: 0,
            seq: 0,
            written: 0,
        })
    }
    pub fn push(&mut self, row: &impl Serialize) -> Result<()> {
        let mut data = serde_json::to_vec(row)?;
        if self.path.extension().is_some_and(|x| x == "rdz") {
            data = pack(&data)?;
        } else {
            data.push(b'\n');
        }
        let n = data.len() as u64;
        if self.active > 0 && self.active + n > self.budget / 8 {
            self.file.take();
            self.seq += 1;
            let dest = self.path.with_file_name(format!(
                "{}.{:010}",
                self.path.file_name().unwrap().to_string_lossy(),
                self.seq
            ));
            ensure!(!dest.exists(), "segment collision");
            fs::rename(&self.path, &dest)?;
            self.sealed.push_back((dest, self.active));
            self.active = 0;
            self.file = Some(File::create_new(&self.path)?);
        }
        let file = self.file.as_mut().context("rotation failed")?;
        file.write_all(&data)?;
        file.flush()?;
        self.active += n;
        self.written += n;
        while self.active + self.sealed.iter().map(|x| x.1).sum::<u64>() > self.budget {
            let Some((old, _)) = self.sealed.front() else {
                break;
            };
            // Only segments created by this writer are eligible for expiration.
            fs::remove_file(old)?;
            self.sealed.pop_front();
        }
        Ok(())
    }
}

pub fn read_rows<T: DeserializeOwned>(
    dir: &Path,
    name: &str,
    mut accept: impl FnMut(T),
) -> Result<usize> {
    let prefix = format!("{name}.");
    let mut paths = Vec::new();
    for f in fs::read_dir(dir)? {
        let p = f?.path();
        if p.file_name()
            .and_then(|x| x.to_str())
            .and_then(|x| x.strip_prefix(&prefix))
            .is_some_and(|s| s.len() == 10 && s.bytes().all(|x| x.is_ascii_digit()))
        {
            paths.push(p);
        }
    }
    paths.sort();
    let current = dir.join(name);
    if current.is_file() {
        paths.push(current);
    }
    let mut bad = 0;
    for path in paths {
        let mut r = BufReader::new(File::open(&path)?);
        while !r.fill_buf()?.is_empty() {
            let bytes = if name.ends_with(".rdz") {
                match unpack(&mut r) {
                    Ok(v) => v,
                    Err(e) => {
                        eprintln!("{}: {e}", path.display());
                        bad += 1;
                        break;
                    }
                }
            } else {
                let mut v = vec![];
                r.read_until(b'\n', &mut v)?;
                v
            };
            match serde_json::from_slice(&bytes) {
                Ok(row) => accept(row),
                Err(e) => {
                    bad += 1;
                    if bad == 1 {
                        eprintln!("{}: {e}", path.display());
                    }
                }
            }
        }
    }
    Ok(bad)
}

pub fn heartbeat(dir: &Path, state: &serde_json::Value) -> Result<()> {
    write_state(dir, "heartbeat", state)
}
pub fn write_state(dir: &Path, name: &str, state: &serde_json::Value) -> Result<()> {
    let tmp = dir.join(format!("{name}.tmp"));
    fs::write(&tmp, serde_json::to_vec(state)?)?;
    fs::rename(tmp, dir.join(format!("{name}.json")))?;
    Ok(())
}
pub fn log(dir: &Path, msg: &str) {
    eprintln!("{msg}");
    if let Ok(mut f) = OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join("health.log"))
    {
        let _ = writeln!(f, "{} {msg}", chrono::Utc::now().to_rfc3339());
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compression_and_tail_recovery() {
        let b = "快照 abc 123".repeat(1000);
        let v = pack(b.as_bytes()).unwrap();
        assert!(v.len() < b.len());
        assert_eq!(unpack(&mut &v[..]).unwrap(), b.as_bytes());
        assert!(unpack(&mut &v[..v.len() - 2]).is_err());
    }
    #[test]
    fn expired_segments_only_and_chronological_read() {
        let dir = std::env::temp_dir().join(format!(
            "radar-roll-{}-{}",
            std::process::id(),
            chrono::Utc::now().timestamp_micros()
        ));
        fs::create_dir(&dir).unwrap();
        let mut j = Journal::new(&dir, "metrics.jsonl", 80).unwrap();
        for i in 100..200 {
            j.push(&i).unwrap();
        }
        drop(j);
        let mut values = vec![];
        assert_eq!(
            read_rows(&dir, "metrics.jsonl", |i: u32| values.push(i)).unwrap(),
            0
        );
        assert_eq!(values, (180..200).collect::<Vec<_>>());
        fs::remove_dir_all(dir).unwrap();
    }
}
