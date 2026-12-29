//! Nur die JSON-Liste observation.rungs. Keine Operanden und keine E/A.
use std::io::Write;

const CAPACITY: usize = 64 * 1024;
const MAX_SHAPE: usize = 1 + 16 * (1 + 16 + 64);

fn count(input: &mut &[u8], max: usize) -> Option<usize> {
    let (&n, rest) = input.split_first()?;
    *input = rest;
    (1..=max).contains(&(n as usize)).then_some(n as usize)
}

fn take<'a>(input: &mut &'a [u8], n: usize) -> Option<&'a [u8]> {
    let (a, b) = input.split_at_checked(n)?;
    *input = b;
    Some(a)
}

fn boolean(value: u8) -> &'static [u8] {
    if value == 0 {
        b"false"
    } else {
        b"true"
    }
}

fn encode(mut shape: &[u8], mut bits: &[u8], mut out: &mut [u8]) -> Option<usize> {
    let capacity = out.len();
    if bits.iter().any(|&v| v > 1) {
        return None;
    }
    out.write_all(b"[").ok()?;
    for rung in 0..count(&mut shape, 16)? {
        // Im Scan folgen die Sammelpunkte den Kontakten, im JSON stehen sie
        // davor. Nur Sichten für ein Netzwerk merken, keine Signale nachrechnen.
        let mut slots: [(&[u8], &[u8]); 16] = [(&[], &[]); 16];
        let sections = &mut slots[..count(&mut shape, 16)?];
        let mut total = 0;
        for section in sections.iter_mut() {
            let n = count(&mut shape, 8)?;
            let lengths = take(&mut shape, n)?;
            if lengths.iter().any(|n| !(1..=8).contains(n)) {
                return None;
            }
            let contacts: usize = lengths.iter().map(|&n| n as usize).sum();
            total += contacts;
            if total > 64 {
                return None;
            }
            *section = (lengths, take(&mut bits, 2 * contacts + 1)?);
        }
        let coil = *sections.last()?.1.last()?;
        if rung != 0 {
            out.write_all(b", ").ok()?;
        }
        out.write_all(br#"{"coil": "#).ok()?;
        out.write_all(boolean(coil)).ok()?;
        out.write_all(br#", "sections": ["#).ok()?;
        for (i, &(lengths, values)) in sections.iter().enumerate() {
            let (&flow, mut pairs) = values.split_last()?;
            if i != 0 {
                out.write_all(b", ").ok()?;
            }
            out.write_all(br#"{"flow": "#).ok()?;
            out.write_all(boolean(flow)).ok()?;
            out.write_all(br#", "branches": ["#).ok()?;
            for (j, &n) in lengths.iter().enumerate() {
                if j != 0 {
                    out.write_all(b", ").ok()?;
                }
                out.write_all(b"[").ok()?;
                for k in 0..n {
                    let pair = take(&mut pairs, 2)?;
                    if k != 0 {
                        out.write_all(b", ").ok()?;
                    }
                    out.write_all(br#"{"value": "#).ok()?;
                    out.write_all(boolean(pair[0])).ok()?;
                    out.write_all(br#", "flow": "#).ok()?;
                    out.write_all(boolean(pair[1])).ok()?;
                    out.write_all(b"}").ok()?;
                }
                out.write_all(b"]").ok()?;
            }
            out.write_all(b"]}").ok()?;
        }
        out.write_all(b"]}").ok()?;
    }
    if !shape.is_empty() || !bits.is_empty() {
        return None;
    }
    out.write_all(b"]").ok()?;
    Some(capacity - out.len())
}

/// Positive Bytezahl, -1 bei Pufferfehler, -2 bei ungültigem Bild.
/// Nur bei Erfolg darf der Aufrufer das Ergebnis verwenden.
///
/// # Safety
/// Beide Eingabebereiche müssen für die angegebene Länge lesbar sein.
/// Der getrennte Ausgabepuffer muss exklusiv beschreibbar sein.
#[no_mangle]
pub unsafe extern "C" fn sentinel_kop_json_v1(
    shape: *const u8,
    shape_len: usize,
    bits: *const u8,
    bits_len: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if shape.is_null()
        || bits.is_null()
        || output.is_null()
        || shape_len > MAX_SHAPE
        || bits_len > super::MAX_FLOW
        || capacity != CAPACITY
    {
        return -1;
    }
    let shape = unsafe { std::slice::from_raw_parts(shape, shape_len) };
    let bits = unsafe { std::slice::from_raw_parts(bits, bits_len) };
    let out = unsafe { std::slice::from_raw_parts_mut(output, capacity) };
    encode(shape, bits, out).map_or(-2, |n| n as i32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_parallel_and_bounds() {
        let mut out = [0; CAPACITY];
        let shape = [1, 1, 2, 1, 1];
        let bits = [1, 0, 0, 1, 1];
        let n = encode(&shape, &bits, &mut out).unwrap();
        assert_eq!(&out[..n], br#"[{"coil": true, "sections": [{"flow": true, "branches": [[{"value": true, "flow": false}], [{"value": false, "flow": true}]]}]}]"#);
        assert!(encode(&shape, &bits, &mut out[..n - 1]).is_none());
        let mut rung = vec![16];
        rung.extend([4, 1, 1, 1, 1].repeat(16));
        let mut shape = vec![16];
        shape.extend(rung.repeat(16));
        assert_eq!(shape.len(), MAX_SHAPE);
        assert!(encode(&shape, &[0; super::super::MAX_FLOW], &mut out).is_some());
    }

    #[test]
    fn invalid_lengths_values_and_pointers() {
        let mut out = [0; CAPACITY];
        let bits = [0, 1, 1];
        let shape = [1; 4];
        for s in [
            &[][..],
            &[0],
            &[17],
            &[1, 0],
            &[1, 17],
            &[1, 1, 9],
            &[1, 1, 1, 0],
            &[1, 1, 1, 9],
            &[1; 5],
        ] {
            assert!(encode(s, &bits, &mut out).is_none());
        }
        for b in [&[][..], &[0, 1], &[1, 0, 2], &[0; 4]] {
            assert!(encode(&shape, b, &mut out).is_none());
        }
        assert!(encode(
            &[1, 2, 8, 8, 8, 8, 8, 8, 8, 8, 8, 1, 1],
            &[0; 132],
            &mut out
        )
        .is_none());
        let mut call =
            |s, n, b, m, c| unsafe { sentinel_kop_json_v1(s, n, b, m, out.as_mut_ptr(), c) };
        let (s, b) = (shape.as_ptr(), bits.as_ptr());
        let null = std::ptr::null();
        assert_eq!(call(s, 4, b, 3, CAPACITY - 1), -1);
        assert_eq!(call(null, 4, b, 3, CAPACITY), -1);
        assert_eq!(call(s, 4, null, 3, CAPACITY), -1);
        assert_eq!(call(s, 4, b, 2, CAPACITY), -2);
        assert!(call(s, 4, b, 3, CAPACITY) > 0);
    }
}
