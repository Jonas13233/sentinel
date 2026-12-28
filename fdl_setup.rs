//! Nur Prüfung der beiden Einrichtungsaufträge im Mischprofil. Keine E/A.

fn valid(raw: &[u8], master: u32, station: u32, fc: u32, dsap: u32, ident: u32) -> bool {
    if master > 125 || station > 125 || master == station || !matches!(fc, 0x6d | 0x5d | 0x7d) {
        return false;
    }
    let config = match ident {
        0x0017 => [0x21, 0x11],
        0x0015 => [0x00, 0x13],
        _ => return false,
    };
    let [0x68, len, repeat, 0x68, da, sa, control, service, 62, du @ .., fcs, 0x16] = raw else {
        return false;
    };
    if usize::from(*len) != du.len() + 5
        || len != repeat
        || u32::from(*da) != (station | 128)
        || u32::from(*sa) != (master | 128)
        || u32::from(*control) != fc
        || u32::from(*service) != dsap
        || raw[4..raw.len() - 2]
            .iter()
            .copied()
            .fold(0u8, u8::wrapping_add)
            != *fcs
    {
        return false;
    }
    match (dsap, du) {
        // LOCK + Watchdog, Faktoren, minTSDR, Ident, Gruppe, fünf Nullparameter.
        (61, [0x88, 100, 1, 30, hi, lo, 0, 0, 0, 0, 0, 0]) => {
            u32::from(u16::from_be_bytes([*hi, *lo])) == ident
        }
        (62, data) => data == config,
        _ => false,
    }
}

/// 1 nur bei exakter Übereinstimmung mit dem erwarteten Einrichtungsauftrag.
///
/// # Safety
/// Ist raw nicht null und len gleich 13 oder 23, müssen len Bytes während
/// des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_setup_v1(
    raw: *const u8,
    len: usize,
    master: u32,
    station: u32,
    fc: u32,
    dsap: u32,
    ident: u32,
) -> u32 {
    if raw.is_null() || !matches!(len, 13 | 23) {
        return 0;
    }
    let raw = unsafe { std::slice::from_raw_parts(raw, len) };
    u32::from(valid(raw, master, station, fc, dsap, ident))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_setup_and_single_bit_errors() {
        let prm = [
            104, 17, 17, 104, 129, 128, 125, 61, 62, 136, 100, 1, 30, 0, 23, 0, 0, 0, 0, 0, 0, 27,
            22,
        ];
        let cfg = [104, 7, 7, 104, 131, 128, 93, 62, 62, 0, 19, 239, 22];
        for (frame, s, fc, sap, id) in [(&prm[..], 1, 125, 61, 23), (&cfg[..], 3, 93, 62, 21)] {
            let check = |data: &[u8]| unsafe {
                sentinel_fdl_setup_v1(data.as_ptr(), data.len(), 0, s, fc, sap, id)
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
            assert!(!valid(frame, 0, s, fc, 123 - sap, id));
            assert!(!valid(frame, 0, s, fc, sap, 44 - id));
            assert!(!valid(frame, 0, s, fc, sap, id + 65536));
            assert!(!valid(frame, 0, s, fc, sap + 256, id));
            assert!(!valid(frame, 0, s, fc + 256, sap, id));
        }
        assert_eq!(
            unsafe { sentinel_fdl_setup_v1(std::ptr::null(), 23, 0, 1, 125, 61, 23) },
            0
        );
    }

    #[test]
    fn watchdog_factors_must_match_even_with_valid_checksum() {
        let mut frame = [
            104, 17, 17, 104, 129, 128, 125, 61, 62, 136, 100, 1, 30, 0, 23, 0, 0, 0, 0, 0, 0, 27,
            22,
        ];
        for pair in 0..=u16::MAX {
            frame[10..12].copy_from_slice(&pair.to_be_bytes());
            frame[21] = frame[4..21].iter().copied().fold(0u8, u8::wrapping_add);
            assert_eq!(valid(&frame, 0, 1, 125, 61, 23), pair == 0x6401);
        }
    }
}
