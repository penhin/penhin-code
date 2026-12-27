use serde_json::Value;
use std::{
    fs::{self, File},
    io::{self, Read, Write},
    path::Path,
};
use tempfile::NamedTempFile;

// One JSON line followed by the original installer bytes. Never publish a partial pair.
const LIMIT: u64 = 256 * 1024 * 1024;

pub fn store(path: &Path, metadata: &Value, bytes: &[u8]) -> io::Result<()> {
    let directory = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    fs::create_dir_all(directory)?;
    let mut file = NamedTempFile::new_in(directory)?;
    writeln!(file, "{metadata}")?;
    if bytes.is_empty() || file.as_file().metadata()?.len() + bytes.len() as u64 > LIMIT {
        return Err(io::ErrorKind::InvalidData.into());
    }
    file.write_all(bytes)?;
    file.as_file().sync_all()?;
    file.persist(path)?;
    Ok(())
}

pub fn read(path: &Path) -> io::Result<(Value, Vec<u8>)> {
    let file = File::open(path)?;
    let size = file.metadata()?.len();
    if size > LIMIT {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut data = Vec::with_capacity(size as usize);
    file.take(size).read_to_end(&mut data)?;
    let end = data
        .iter()
        .position(|&b| b == b'\n')
        .ok_or(io::ErrorKind::InvalidData)?;
    if data.len() as u64 != size || end + 1 == data.len() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let metadata = serde_json::from_slice(&data[..end])?;
    data.drain(..=end);
    Ok((metadata, data))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn keeps_the_last_complete_package_until_replaced() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("nested/pending.update");
        let metadata = json!({"version":"0.2.0","notes":"first\nsecond"});
        let installer = b"MZ\x00\n\xff\r";
        store(&path, &metadata, installer).unwrap();
        assert!(store(&path, &Value::Null, &[]).is_err());
        assert_eq!(read(&path).unwrap(), (metadata, installer.to_vec()));
        let next = json!({"version":"0.3.0"});
        store(&path, &next, b"new").unwrap();
        assert_eq!(read(&path).unwrap(), (next, b"new".to_vec()));
    }

    #[test]
    fn rejects_malformed_truncated_and_oversized_entries() {
        let file = NamedTempFile::new().unwrap();
        for contents in ["", "{}\n", "{}MZ", "bad\nMZ"] {
            fs::write(file.path(), contents).unwrap();
            assert!(read(file.path()).is_err());
        }
        file.as_file().set_len(LIMIT + 1).unwrap();
        assert!(read(file.path()).is_err());
    }
}
