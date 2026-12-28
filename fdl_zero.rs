//! Nur Prüfung eines bereits serialisierten Null-DX. Kein Encoder, keine E/A.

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

#[cfg(test)]
mod tests {
    use super::*;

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
