//! Prüfung und optionale Vorbereitung der Einrichtungsaufträge im Mischprofil. Keine E/A.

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

/// Erst nach zwei bestätigten Diagnoserunden verwendbar: Set_Prm (7D)
/// und nach dessen SC Chk_Cfg (5D). Keine anderen FC- oder DU-Varianten.
///
/// # Safety
/// Ist dst nicht null und len gleich 36, müssen 36 Bytes während des
/// Aufrufs exklusiv beschreibbar sein. Bei Fehler keine Ausgabe.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_setup_plan_v1(
    master: u32,
    station: u32,
    ident: u32,
    dst: *mut u8,
    len: usize,
) -> usize {
    if dst.is_null() || len != 36 || master > 125 || station > 125 || master == station {
        return 0;
    }
    let cfg = match ident {
        0x0017 => [0x21, 0x11],
        0x0015 => [0x00, 0x13],
        _ => return 0,
    };
    let da = 0x80 | station as u8;
    let sa = 0x80 | master as u8;
    let mut block = [0u8; 36];
    let (prm, config) = block.split_at_mut(23);
    // Gruppe und fünf Parameterbytes bleiben null.
    prm[..15].copy_from_slice(&[
        0x68,
        17,
        17,
        0x68,
        da,
        sa,
        0x7d,
        61,
        62,
        0x88,
        100,
        1,
        30,
        0,
        ident as u8,
    ]);
    config[..11].copy_from_slice(&[0x68, 7, 7, 0x68, da, sa, 0x5d, 62, 62, cfg[0], cfg[1]]);
    for frame in [prm, config] {
        let end = frame.len() - 2;
        frame[end] = frame[4..end].iter().copied().fold(0u8, u8::wrapping_add);
        frame[end + 1] = 0x16;
    }
    unsafe { std::ptr::copy_nonoverlapping(block.as_ptr(), dst, block.len()) };
    len
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn setup_plan_all_addresses_and_identifiers() {
        let mut block = [0; 36];
        for m in 0..=125 {
            for s in 0..=125 {
                for id in [21, 23] {
                    let n = unsafe { sentinel_fdl_setup_plan_v1(m, s, id, block.as_mut_ptr(), 36) };
                    if m == s {
                        assert_eq!(n, 0);
                    } else {
                        assert_eq!(n, 36);
                        assert!(valid(&block[..23], m, s, 0x7d, 61, id));
                        assert!(valid(&block[23..], m, s, 0x5d, 62, id));
                    }
                }
            }
        }
    }

    #[test]
    fn setup_plan_no_partial_or_wrapped_output() {
        let mut dst = [0xa5; 38];
        let ptr = dst[1..].as_mut_ptr();
        for n in 0..=37 {
            if n != 36 {
                assert_eq!(unsafe { sentinel_fdl_setup_plan_v1(0, 1, 23, ptr, n) }, 0);
            }
        }
        for (m, s, id) in [
            (0, 0, 21),
            (126, 1, 23),
            (0, 126, 21),
            (0, 257, 21),
            (0, 1, 22),
            (0, 1, 65559),
            (u32::MAX, 1, 23),
        ] {
            assert_eq!(unsafe { sentinel_fdl_setup_plan_v1(m, s, id, ptr, 36) }, 0);
        }
        assert_eq!(
            unsafe { sentinel_fdl_setup_plan_v1(0, 1, 23, std::ptr::null_mut(), 36) },
            0
        );
        assert_eq!(dst, [0xa5; 38]);
        assert_eq!(unsafe { sentinel_fdl_setup_plan_v1(0, 1, 23, ptr, 36) }, 36);
        assert_eq!((dst[0], dst[37]), (0xa5, 0xa5));
    }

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
