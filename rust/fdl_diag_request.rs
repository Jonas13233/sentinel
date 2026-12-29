//! Prüfung einzelner Slave_Diag und optionale Vorbereitung im Mischprofil. Kein Transport.

fn valid(raw: &[u8], master: u32, station: u32, fc: u32) -> bool {
    if master > 125 || station > 125 || master == station || !matches!(fc, 0x6d | 0x5d | 0x7d) {
        return false;
    }
    let [0x68, 5, 5, 0x68, da, sa, control, 0x3c, 0x3e, fcs, 0x16] = raw else {
        return false;
    };
    u32::from(*da) == (station | 0x80)
        && u32::from(*sa) == (master | 0x80)
        && u32::from(*control) == fc
        && u32::from(*fcs) == (station + master + fc + 60 + 62) % 256
}

/// 1 nur für die erwartete Diagnoseanfrage. Beide Erweiterungsbits
/// tragen zusammen 256 bei und ändern die FCS modulo 256 nicht.
///
/// # Safety
/// Ist raw nicht null und len gleich 11, müssen die elf Bytes während
/// des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_diag_request_v1(
    raw: *const u8,
    len: usize,
    master: u32,
    station: u32,
    fc: u32,
) -> u32 {
    if raw.is_null() || len != 11 {
        return 0;
    }
    let raw = unsafe { std::slice::from_raw_parts(raw, len) };
    u32::from(valid(raw, master, station, fc))
}

/// Die drei festen Diagnoseanforderungen im Mischprofil in FC-Reihenfolge.
/// Keine E/A; ob und wann ein Auftrag zulässig ist, bestimmt der Aufrufer.
///
/// # Safety
/// Ist dst nicht null und len gleich 33, müssen die 33 Bytes während des
/// Aufrufs exklusiv beschreibbar sein. Bei Fehler keine Teilausgabe.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_diag_plan_v1(
    master: u32,
    station: u32,
    dst: *mut u8,
    len: usize,
) -> usize {
    if dst.is_null() || len != 33 || master > 125 || station > 125 || master == station {
        return 0;
    }
    let da = 0x80 | station as u8;
    let sa = 0x80 | master as u8;
    let data = unsafe { std::slice::from_raw_parts_mut(dst, len) };
    let (frames, _) = data.as_chunks_mut::<11>();
    for (frame, fc) in frames.iter_mut().zip([0x6d, 0x5d, 0x7d]) {
        let fcs = da.wrapping_add(sa).wrapping_add(fc).wrapping_add(60 + 62);
        *frame = [0x68, 5, 5, 0x68, da, sa, fc, 60, 62, fcs, 0x16];
    }
    len
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_plan_for_all_station_pairs() {
        let mut data = [0; 33];
        for m in 0..=125 {
            for s in 0..=125 {
                let n = unsafe { sentinel_fdl_diag_plan_v1(m, s, data.as_mut_ptr(), 33) };
                if m == s {
                    assert_eq!(n, 0);
                } else {
                    assert_eq!(n, 33);
                    let (frames, _) = data.as_chunks::<11>();
                    for (frame, fc) in frames.iter().zip([109, 93, 125]) {
                        assert!(valid(frame, m, s, fc));
                    }
                }
            }
        }
    }

    #[test]
    fn reject_invalid_plan_without_partial_writes() {
        let mut data = [0xa5; 35];
        let ptr = data[1..].as_mut_ptr();
        for n in 0..=34 {
            if n != 33 {
                assert_eq!(unsafe { sentinel_fdl_diag_plan_v1(0, 1, ptr, n) }, 0);
            }
        }
        for (m, s) in [(0, 0), (126, 0), (0, 126), (0, 257), (u32::MAX, 1)] {
            assert_eq!(unsafe { sentinel_fdl_diag_plan_v1(m, s, ptr, 33) }, 0);
        }
        assert_eq!(
            unsafe { sentinel_fdl_diag_plan_v1(0, 1, std::ptr::null_mut(), 33) },
            0
        );
        assert_eq!(data, [0xa5; 35]);
        assert_eq!(unsafe { sentinel_fdl_diag_plan_v1(125, 0, ptr, 33) }, 33);
        assert_eq!((data[0], data[34]), (0xa5, 0xa5));
    }

    #[test]
    fn exact_request_and_single_bit_errors() {
        let frame = [104, 5, 5, 104, 129, 128, 109, 60, 62, 232, 22];
        let check = |data: &[u8]| unsafe {
            sentinel_fdl_diag_request_v1(data.as_ptr(), data.len(), 0, 1, 109)
        };
        assert_eq!(check(&frame), 1);
        for i in 0..frame.len() {
            assert_eq!(check(&frame[..i]), 0);
            for bit in 0..8 {
                let mut bad = frame;
                bad[i] ^= 1 << bit;
                assert_eq!(check(&bad), 0);
            }
        }
        assert!(!valid(&frame, 256, 1, 109));
        assert!(!valid(&frame, 0, 257, 109));
        assert!(!valid(&frame, 0, 1, 365));
        assert_eq!(
            unsafe { sentinel_fdl_diag_request_v1(std::ptr::null(), 11, 0, 1, 109) },
            0
        );
    }

    #[test]
    fn only_diagnosis_even_with_matching_checksum() {
        for dsap in 0..=u8::MAX {
            for ssap in 0..=u8::MAX {
                let fcs = 110u8.wrapping_add(dsap).wrapping_add(ssap);
                let frame = [104, 5, 5, 104, 129, 128, 109, dsap, ssap, fcs, 22];
                assert_eq!(valid(&frame, 0, 1, 109), (dsap, ssap) == (60, 62));
            }
        }
        let no_extensions = [104, 5, 5, 104, 1, 0, 109, 60, 62, 232, 22];
        assert!(!valid(&no_extensions, 0, 1, 109));
    }
}
