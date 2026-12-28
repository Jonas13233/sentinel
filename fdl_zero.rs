//! Getrennte Prüfung und Vorbereitung von Null-DX. Keine E/A.

fn zero(raw: &[u8], master: u32, station: u32, fc: u32, outputs: u32) -> bool {
    if master > 125 || station > 125 || master == station || !matches!(fc, 0x6d | 0x5d | 0x7d) {
        return false;
    }
    let (da, sa, control, fcs) = match (outputs, raw) {
        (0, [0x10, da, sa, control, fcs, 0x16])
        | (2, [0x68, 5, 5, 0x68, da, sa, control, 0, 0, fcs, 0x16]) => (*da, *sa, *control, *fcs),
        _ => return false,
    };
    u32::from(da) == station
        && u32::from(sa) == master
        && u32::from(control) == fc
        && da.wrapping_add(sa).wrapping_add(control) == fcs
}

/// 1 nur für die erwartete Nullanforderung, sonst 0. Keine Schreibfreigabe.
///
/// # Safety
/// Ist raw nicht null und len gleich 6 oder 11, müssen len Bytes während
/// des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_zero_dx_v1(
    raw: *const u8,
    len: usize,
    master: u32,
    station: u32,
    fc: u32,
    outputs: u32,
) -> u32 {
    if raw.is_null() || !matches!(len, 6 | 11) {
        return 0;
    }
    let raw = unsafe { std::slice::from_raw_parts(raw, len) };
    u32::from(zero(raw, master, station, fc, outputs))
}

/// Drei unveränderliche Vorlagen in der Reihenfolge 6D, 5D, 7D.
/// Keine Sollwerte als Argument. Nur SD1 ohne DU oder SD2 mit zwei Nullbytes.
/// Bei ungültiger Eingabe 0 und keine Änderung am Ziel.
///
/// # Safety
/// Ist dst nicht null und len gleich 18 oder 33, müssen len Bytes während
/// des Aufrufs initialisiert und exklusiv beschreibbar sein. Kein Zeiger wird gespeichert.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_zero_plan_v1(
    master: u32,
    station: u32,
    outputs: u32,
    dst: *mut u8,
    len: usize,
) -> usize {
    if dst.is_null() || master > 125 || station > 125 || master == station {
        return 0;
    }
    let size = match (outputs, len) {
        (0, 18) => 6,
        (2, 33) => 11,
        _ => return 0,
    };
    let da = station as u8;
    let sa = master as u8;
    let data = unsafe { std::slice::from_raw_parts_mut(dst, len) };
    for (frame, fc) in data.chunks_exact_mut(size).zip([0x6d, 0x5d, 0x7d]) {
        let fcs = da.wrapping_add(sa).wrapping_add(fc);
        if outputs == 0 {
            frame.copy_from_slice(&[0x10, da, sa, fc, fcs, 0x16]);
        } else {
            frame.copy_from_slice(&[0x68, 5, 5, 0x68, da, sa, fc, 0, 0, fcs, 0x16]);
        }
    }
    len
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zero_plan_only_exact_buffers() {
        let mut data = [0xa5; 35];
        for (m, s, w) in [(0, 1, 0), (0, 1, 2), (125, 124, 0), (124, 125, 2)] {
            let size = if w == 0 { 6 } else { 11 };
            for n in 0..=34 {
                data.fill(0xa5);
                let out = data[1..].as_mut_ptr();
                let result = unsafe { sentinel_fdl_zero_plan_v1(m, s, w, out, n) };
                if n != 3 * size {
                    assert_eq!(result, 0);
                    assert_eq!(data, [0xa5; 35]);
                    continue;
                }
                assert_eq!(result, n);
                assert_eq!(data[0], 0xa5);
                assert!(data[n + 1..].iter().all(|&b| b == 0xa5));
                for (i, fc) in [0x6d, 0x5d, 0x7d].into_iter().enumerate() {
                    let start = 1 + i * size;
                    assert!(zero(&data[start..start + size], m, s, fc, w));
                }
            }
        }
    }

    #[test]
    fn zero_plan_rejects_bad_addresses_and_widths_without_writing() {
        let mut data = [0xa5; 33];
        for (m, s, w) in [
            (0, 0, 2),
            (125, 125, 0),
            (126, 0, 2),
            (1, 126, 0),
            (u32::MAX, 1, 0),
            (2, 257, 2),
            (0, 1, 1),
            (1, 0, 258),
        ] {
            for n in [18, 33, usize::MAX] {
                let out = data.as_mut_ptr();
                assert_eq!(unsafe { sentinel_fdl_zero_plan_v1(m, s, w, out, n) }, 0);
                assert_eq!(data, [0xa5; 33]);
            }
        }
        let null = std::ptr::null_mut();
        assert_eq!(unsafe { sentinel_fdl_zero_plan_v1(0, 1, 2, null, 33) }, 0);
    }

    #[test]
    fn exact_request_and_single_bit_errors() {
        let short = [16, 3, 0, 109, 112, 22];
        let long = [104, 5, 5, 104, 125, 124, 125, 0, 0, 118, 22];
        for (frame, m, s, fc, width) in [(&short[..], 0, 3, 109, 0), (&long[..], 124, 125, 125, 2)]
        {
            let check = |data: &[u8]| unsafe {
                sentinel_fdl_zero_dx_v1(data.as_ptr(), data.len(), m, s, fc, width)
            };
            assert_eq!(check(frame), 1);
            for i in 0..frame.len() {
                assert_eq!(check(&frame[..i]), 0);
                for bit in 0..8 {
                    let mut bad = frame.to_vec();
                    bad[i] ^= 1 << bit;
                    assert_eq!(check(&bad), 0);
                }
            }
            assert!(!zero(frame, m, s, fc, 2 - width));
            assert!(!zero(frame, s, m, fc, width));
            assert!(!zero(frame, m, s, fc + 256, width));
            assert!(!zero(frame, m, s + 256, fc, width));
            assert!(!zero(frame, m + 256, s, fc, width));
        }
    }

    #[test]
    fn valid_checksum_never_admits_nonzero_word() {
        for word in 0..=u16::MAX {
            let [lo, hi] = word.to_le_bytes();
            let fcs = 94u8.wrapping_add(lo).wrapping_add(hi);
            let data = [104, 5, 5, 104, 1, 0, 93, lo, hi, fcs, 22];
            assert_eq!(zero(&data, 0, 1, 93, 2), word == 0);
        }
        assert!(!zero(&[16, 1, 1, 93, 95, 22], 1, 1, 93, 0));
        assert!(!zero(&[16, 1, 0, 8, 9, 22], 0, 1, 8, 0));
        assert_eq!(
            unsafe { sentinel_fdl_zero_dx_v1(std::ptr::null(), 6, 0, 1, 93, 0) },
            0
        );
    }
}
