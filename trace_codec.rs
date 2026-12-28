//! Nur die flüchtige V1-Zeitreihe einer Simulatorstation, kein Ringzugriff.
use std::io::Write;

const SAMPLES: usize = 512;
const SAFE: u64 = (1 << 53) - 1;
const HEADER: usize = 42; // ID (32 ASCII), Adresse, Warnung, discarded (LE u64)
const ROW: usize = 29; // seq, t_us, Generation (LE u64), I/Q (LE u16), Modus
const MAX_IMAGE: usize = HEADER + SAMPLES * ROW;
// Höchstens 160 Bytes je Eintrag einschließlich Trenner, unter 256 für den Rahmen.
const CAPACITY: usize = 96 * 1024;

fn encode(image: &[u8], mut out: &mut [u8]) -> Option<usize> {
    let capacity = out.len();
    let (meta, data) = image.split_at_checked(HEADER)?;
    let id = std::str::from_utf8(&meta[..32]).ok()?;
    let address = meta[32];
    let warning = meta[33];
    let discarded = u64::from_le_bytes(meta[34..].try_into().ok()?);
    let (rows, rest) = data.as_chunks::<ROW>();
    if !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        || address > 125
        || address == 2
        || warning > 1
        || !rest.is_empty()
        || rows.len() > SAMPLES
        || (discarded != 0 && rows.len() != SAMPLES)
        || discarded > SAFE - rows.len() as u64
    {
        return None;
    }
    write!(out, r#"{{"version": 1, "project_id": "{id}", "address": {address}, "capacity": {SAMPLES}, "discarded": {discarded}, "samples": ["#).ok()?;
    let mut previous_time = None;
    let mut previous_gen = 0;
    for (index, row) in rows.iter().enumerate() {
        let seq = u64::from_le_bytes(row[..8].try_into().ok()?);
        let time = u64::from_le_bytes(row[8..16].try_into().ok()?);
        let generation = u64::from_le_bytes(row[16..24].try_into().ok()?);
        let inputs = u16::from_le_bytes([row[24], row[25]]);
        let outputs = u16::from_le_bytes([row[26], row[27]]);
        if seq != discarded + index as u64 + 1 || !(previous_gen..=SAFE).contains(&generation) {
            return None;
        }
        previous_gen = generation;
        if index != 0 {
            out.write_all(b", ").ok()?;
        }
        if row[28] == 0 {
            if time != 0 || inputs != 0 || outputs != 0 {
                return None;
            }
            write!(out, r#"{{"seq": {seq}, "t_us": null, "mode": "ERROR", "stop_generation": {generation}, "inputs": null, "outputs": null}}"#).ok()?;
        } else {
            let mode = match row[28] {
                1 => "RUN",
                2 => "STOP",
                _ => return None,
            };
            if time > SAFE
                || previous_time.is_some_and(|t| time < t)
                || (previous_time.is_none() && discarded == 0 && time != 0)
            {
                return None;
            }
            previous_time = Some(time);
            write!(out, r#"{{"seq": {seq}, "t_us": {time}, "mode": "{mode}", "stop_generation": {generation}, "inputs": {inputs}, "outputs": {outputs}}}"#).ok()?;
        }
    }
    out.write_all(if warning == 1 {
        br#"], "recorder_error": true}"#
    } else {
        b"]}"
    })
    .ok()?;
    Some(capacity - out.len())
}

/// Liefert nur bei Erfolg die verwendbare positive Bytezahl.
/// -1: ungültige Puffer, -2: ungültiges Abbild. Fehlerausgaben verwerfen.
///
/// # Safety
/// Das Eingabebild muss für die angegebene Länge lesbar, der getrennte
/// Ausgabepuffer für die angegebene Kapazität exklusiv beschreibbar sein.
#[no_mangle]
pub unsafe extern "C" fn sentinel_trace_json_v1(
    image: *const u8,
    bytes: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if image.is_null() || bytes > MAX_IMAGE || output.is_null() || capacity != CAPACITY {
        return -1;
    }
    let input = unsafe { std::slice::from_raw_parts(image, bytes) };
    let out = unsafe { std::slice::from_raw_parts_mut(output, capacity) };
    encode(input, out).map_or(-2, |n| n as i32)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn header() -> Vec<u8> {
        let mut buf = vec![b'a'; 32];
        buf.extend([125, 1]);
        buf.extend(0u64.to_le_bytes());
        buf
    }

    fn row(buf: &mut Vec<u8>, seq: u64, us: u64, gen: u64, mode: u8) {
        buf.extend(seq.to_le_bytes());
        buf.extend(us.to_le_bytes());
        buf.extend(gen.to_le_bytes());
        buf.extend([0, 0, 0, 0, mode]);
    }

    #[test]
    fn short_full_and_invalid_abi() {
        let mut dst = vec![0; CAPACITY];
        let mut image = header();
        let size = encode(&image, &mut dst).unwrap();
        assert!(dst[..size].ends_with(br#""samples": [], "recorder_error": true}"#));
        image[34..].copy_from_slice(&(SAFE - SAMPLES as u64).to_le_bytes());
        for seq in SAFE - SAMPLES as u64 + 1..=SAFE {
            row(&mut image, seq, SAFE, SAFE, 2);
            let stop = image.len() - 1;
            image[stop - 4..stop].fill(255);
        }
        let size = encode(&image, &mut dst).unwrap();
        assert!(dst[..size]
            .ends_with(br#""inputs": 65535, "outputs": 65535}], "recorder_error": true}"#));
        assert!(encode(&image, &mut dst[..size - 1]).is_none());
        let src = image.as_ptr();
        let out = dst.as_mut_ptr();
        let call = |s, n, d, c| unsafe { sentinel_trace_json_v1(s, n, d, c) };
        assert_eq!(call(src, MAX_IMAGE, out, CAPACITY), size as i32);
        assert_eq!(call(std::ptr::null(), 0, out, CAPACITY), -1);
        assert_eq!(call(src, MAX_IMAGE, std::ptr::null_mut(), CAPACITY), -1);
        assert_eq!(call(src, MAX_IMAGE + 1, out, CAPACITY), -1);
        assert_eq!(call(src, HEADER, out, CAPACITY - 1), -1);
        assert_eq!(call(src, HEADER, out, CAPACITY), -2);
        assert_eq!(call(src, MAX_IMAGE - 1, out, CAPACITY), -2);
        assert_eq!(call(src, HEADER - 1, out, CAPACITY), -2);
        image[34..HEADER].copy_from_slice(&u64::MAX.to_le_bytes());
        assert!(encode(&image, &mut dst).is_none());
    }

    #[test]
    fn reject_invalid_rows_even_after_gap() {
        let mut image = header();
        row(&mut image, 1, 0, 0, 0);
        row(&mut image, 2, 0, 1, 2);
        row(&mut image, 3, 7, 2, 1);
        row(&mut image, 4, 0, 2, 0);
        row(&mut image, 5, 7, 2, 1);
        let mut out = vec![0; CAPACITY];
        assert!(encode(&image, &mut out).is_some());
        let last = HEADER + 4 * ROW;
        for (i, bad) in [
            (0, b'A'),
            (31, 255),
            (32, 2),
            (32, 126),
            (33, 2),
            (HEADER + 8, 1),
            (HEADER + 24, 1),
            (HEADER + 27, 1),
            (HEADER + ROW + 8, 1),
            (last, 4),
            (last + 8, 6),
            (last + 15, 255),
            (last + 16, 1),
            (last + 23, 255),
            (last + 28, 3),
        ] {
            let mut invalid = image.clone();
            invalid[i] = bad;
            assert!(encode(&invalid, &mut out).is_none(), "index {i}");
        }
    }
}
