//! Einmaliger lokaler Transport. Keine Pfade oder Befehle aus dem Projekt.
//! stdin: geprüfter regulärer Dateideskriptor. stdout: eigene anonyme Pipe.
use std::fs;
use std::io::{self, Read, Write};
use std::os::unix::fs::FileTypeExt;
use std::process::ExitCode;

const LIMIT: u64 = 512 * 1024;

fn transfer(input: impl Read, len: u64, mut output: impl Write) -> io::Result<()> {
    if !(1..=LIMIT).contains(&len) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut bytes = Vec::with_capacity(len as usize + 1);
    input.take(len + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 != len {
        return Err(io::ErrorKind::InvalidData.into());
    }
    output.write_all(&bytes)?;
    output.flush()
}

fn run() -> io::Result<()> {
    let source = fs::metadata("/proc/self/fd/0")?;
    let sink = "/proc/self/fd/1";
    if std::env::args_os().len() != 1
        || !source.is_file()
        || !fs::metadata(sink)?.file_type().is_fifo()
        || !fs::read_link(sink)?
            .as_os_str()
            .as_encoded_bytes()
            .starts_with(b"pipe:[")
    {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    transfer(io::stdin().lock(), source.len(), io::stdout().lock())
}

fn main() -> ExitCode {
    if run().is_ok() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_bytes_including_line_breaks() {
        for size in [1, 4095, 4096, LIMIT as usize] {
            let bytes: Vec<_> = (0..size).map(|i| i as u8).collect();
            let mut output = Vec::new();
            transfer(&bytes[..], size as u64, &mut output).unwrap();
            assert_eq!(output, bytes);
        }
    }

    #[test]
    fn no_partial_message_for_wrong_input_size() {
        for len in [0, 1, 3, LIMIT, LIMIT + 1, u64::MAX] {
            let mut output = Vec::new();
            assert!(transfer(&b"ab"[..], len, &mut output).is_err());
            assert!(output.is_empty());
        }
    }

    #[test]
    fn incomplete_write_fails() {
        let mut output = [0; 1];
        assert!(transfer(&b"ab"[..], 2, &mut output[..]).is_err());
    }
}
