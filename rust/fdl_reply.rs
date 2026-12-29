//! Zweite Prüfung genau einer FDL-Antwort des Mischprofils. Kein Streamparser.

/// Zulässiger Anfang genau einer Antwort. Bei SD2 kennt der Decoder
/// die Gesamtlänge erst nach beiden Längenbytes (Rückgabe -1).
fn prefix_size(raw: &[u8]) -> i32 {
    let size = match raw.first() {
        Some(0xe5) => 1,
        Some(0x10) => 6,
        Some(0xa2) => 14,
        Some(0x68) => match raw {
            [_] | [_, 3..=249] => return -1,
            [_, le @ 3..=249, repeated, rest @ ..]
                if le == repeated && (rest.is_empty() || rest[0] == 0x68) =>
            {
                i32::from(*le) + 6
            }
            _ => return 0,
        },
        _ => return 0,
    };
    if raw.len() > size as usize {
        return 0;
    }
    size
}

/// Gesamtlänge, -1 bei noch offener SD2-Länge, 0 bei Widerspruch.
/// Weder Fristentscheidung noch Bestätigung eines vollständigen Rahmens.
///
/// # Safety
/// Bei 1..=255 Bytes muss ein nichtleerer Zeiger für diese Anzahl Bytes
/// während des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_prefix_v1(raw: *const u8, len: usize) -> i32 {
    if raw.is_null() || !(1..=255).contains(&len) {
        return 0;
    }
    prefix_size(unsafe { std::slice::from_raw_parts(raw, len) })
}

fn extension(data: &[u8], address: u8) -> Option<usize> {
    if address & 0x80 == 0 {
        return Some(0);
    }
    data.iter().position(|v| v & 0x80 == 0).map(|i| i + 1)
}

fn reply(raw: &[u8], master: u32, station: u32) -> Option<[u8; 4]> {
    if master > 125 || station > 125 || master == station {
        return None;
    }
    let sd = *raw.first()?;
    let body = match sd {
        0xe5 if raw.len() == 1 => return Some([sd, 0, 0, 0]),
        0x10 if raw.len() == 6 => &raw[1..4],
        0xa2 if raw.len() == 14 => &raw[1..12],
        0x68 if (9..=255).contains(&raw.len())
            && usize::from(raw[1]) + 6 == raw.len()
            && raw[2] == raw[1]
            && raw[3] == sd =>
        {
            &raw[4..raw.len() - 2]
        }
        _ => return None, // Auch Token, Präfixe und angehängte Antworten.
    };
    let (da, sa, fc) = (body[0], body[1], body[2]);
    if raw.last() != Some(&0x16)
        || raw[raw.len() - 2] != body.iter().copied().fold(0u8, u8::wrapping_add)
        || u32::from(da & 0x7f) != master
        || u32::from(sa & 0x7f) != station
        || fc & 0xf0 != 0
    {
        return None;
    }
    let data = &body[3..];
    let dae = extension(data, da)?;
    let sae = extension(&data[dae..], sa)?;
    // Höchstens 246 Bytes für beide Erweiterungen und DU zusammen.
    Some([sd, fc, dae as u8, sae as u8])
}

/// Liefert [SD, FC, Länge DAE, Länge SAE] als big-endian Zahl, sonst 0.
/// SC hat keine Adresse und bestätigt allein weder Dienst noch Teilnehmer.
///
/// # Safety
/// Bei 1..=255 Bytes muss ein nichtleerer Zeiger für diese Anzahl Bytes
/// während des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_reply_v1(
    raw: *const u8,
    len: usize,
    master: u32,
    station: u32,
) -> u32 {
    if raw.is_null() || !(1..=255).contains(&len) {
        return 0;
    }
    let data = unsafe { std::slice::from_raw_parts(raw, len) };
    reply(data, master, station).map_or(0, u32::from_be_bytes)
}

/// SD2-Eingangsdaten des Mischprofils ohne SAPs. Ob die Breite zum
/// Stationsplan passt, entscheidet erst der DP-Aufrufer.
/// Bits 32..39: Bytezahl (2/4), Bits 0..31: Eingangswert, sonst 0 bei Fehler.
///
/// # Safety
/// Bei 11 oder 13 Bytes muss ein nichtleerer Zeiger für diese Anzahl
/// Bytes während des Aufrufs lesbar und unverändert bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_fdl_dx_input_v1(
    raw: *const u8,
    len: usize,
    master: u32,
    station: u32,
) -> u64 {
    if raw.is_null() || !matches!(len, 11 | 13) {
        return 0;
    }
    let data = unsafe { std::slice::from_raw_parts(raw, len) };
    if reply(data, master, station) != Some([0x68, 8, 0, 0]) {
        return 0;
    }
    match &data[7..len - 2] {
        [a, b] => (2 << 32) | u64::from(u16::from_le_bytes([*a, *b])),
        [a, b, c, d] => (4 << 32) | u64::from(u32::from_le_bytes([*a, *b, *c, *d])),
        _ => 0,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn check(raw: &[u8]) -> u32 {
        unsafe { sentinel_fdl_reply_v1(raw.as_ptr(), raw.len(), 0, 1) }
    }

    #[test]
    fn dx_inputs() {
        let decode =
            |raw: &[u8], m, s| unsafe { sentinel_fdl_dx_input_v1(raw.as_ptr(), raw.len(), m, s) };
        let zero = [104, 5, 5, 104, 0, 1, 8, 0, 0, 9, 22];
        let wide = [104, 7, 7, 104, 125, 0, 8, 1, 2, 0, 128, 8, 22];
        assert_eq!(decode(&zero, 0, 1), 2 << 32);
        assert_eq!(decode(&wide, 125, 0), 0x4_8000_0201);
        assert_eq!(decode(&wide, 0, 125), 0);
        assert_eq!(decode(&wide, 381, 0), 0);
        assert_eq!(
            unsafe { sentinel_fdl_dx_input_v1(std::ptr::null(), 11, 0, 1) },
            0
        );
        for i in 0..wide.len() {
            assert_eq!(decode(&wide[..i], 125, 0), 0);
            let mut changed = wide;
            changed[i] ^= 1;
            assert_eq!(decode(&changed, 125, 0), 0);
        }
        // Gültige Hülle, aber fremder Dienst bzw. Adresserweiterung.
        assert_eq!(decode(&[104, 5, 5, 104, 0, 1, 9, 0, 0, 10, 22], 0, 1), 0);
        assert_eq!(decode(&[104, 5, 5, 104, 128, 1, 8, 0, 0, 137, 22], 0, 1), 0);
        assert_eq!(decode(&[104, 5, 5, 104, 0, 129, 8, 0, 0, 137, 22], 0, 1), 0);
        let sd3 = [162, 0, 1, 8, 0, 0, 0, 0, 0, 0, 0, 0, 9, 22];
        assert_ne!(check(&sd3), 0);
        assert_eq!(decode(&sd3, 0, 1), 0);
    }

    #[test]
    fn prefixes_and_trailing_bytes() {
        let size = |raw: &[u8]| unsafe { sentinel_fdl_prefix_v1(raw.as_ptr(), raw.len()) };
        assert_eq!(unsafe { sentinel_fdl_prefix_v1(std::ptr::null(), 1) }, 0);
        assert_eq!(size(&[]), 0);
        for sd in 0..=255 {
            let expected = match sd {
                0xe5 => 1,
                0x10 => 6,
                0xa2 => 14,
                0x68 => -1,
                _ => 0,
            };
            assert_eq!(size(&[sd]), expected);
            if expected > 0 {
                let frame = [sd; 15];
                for len in 1..=expected as usize {
                    assert_eq!(size(&frame[..len]), expected);
                }
                assert_eq!(size(&frame[..expected as usize + 1]), 0);
            }
        }
        let mut frame = [0; 256];
        for le in 0..=255 {
            let valid = (3..=249).contains(&le);
            assert_eq!(size(&[0x68, le]), if valid { -1 } else { 0 });
            for repeated in 0..=255 {
                let n = if valid && le == repeated {
                    i32::from(le) + 6
                } else {
                    0
                };
                assert_eq!(size(&[0x68, le, repeated]), n);
            }
            if valid {
                frame[..4].copy_from_slice(&[0x68, le, le, 0x68]);
                let n = usize::from(le) + 6;
                for len in 4..=n {
                    assert_eq!(size(&frame[..len]), n as i32);
                }
                assert_eq!(size(&frame[..=n]), 0);
                frame[3] = 0x10;
                assert_eq!(size(&frame[..4]), 0);
            }
        }
    }

    #[test]
    fn exact_single_reply_and_every_bit() {
        let diag = [
            0x68, 11, 11, 0x68, 0x80, 0x81, 8, 62, 60, 0, 4, 0, 255, 0, 23, 0x9d, 0x16,
        ];
        assert_eq!(check(&diag), 0x6808_0101);
        for i in 0..diag.len() {
            assert_eq!(check(&diag[..i]), 0);
            for bit in 0..8 {
                let mut changed = diag;
                changed[i] ^= 1 << bit;
                assert_eq!(check(&changed), 0);
            }
        }
        assert_eq!(check(&[0x10, 0, 1, 0, 1, 0x16]), 0x1000_0000);
        assert_eq!(check(&[0xe5]), 0xe500_0000);
        assert_eq!(check(&[0xe5, 0xe5]), 0);
        assert_eq!(check(&[0xdc, 0, 1]), 0);
    }

    #[test]
    fn limits_and_extensions() {
        assert_eq!(
            unsafe { sentinel_fdl_reply_v1(std::ptr::null(), 1, 0, 1) },
            0
        );
        assert_eq!(check(&[0; 256]), 0);
        for (m, s) in [(0, 0), (0, 126), (126, 125), (u32::MAX, 1)] {
            assert_eq!(reply(&[0xe5], m, s), None);
        }
        let mut frame = [0x80; 255];
        frame[..7].copy_from_slice(&[0x68, 249, 249, 0x68, 128, 129, 8]);
        frame[254] = 0x16;
        for (ends, expected) in [(0, 0), (1, 0), (2, 0x6808_f501)] {
            if ends != 0 {
                frame[253 - ends] = 0x3e;
            }
            frame[253] = frame[4..253].iter().copied().fold(0u8, u8::wrapping_add);
            assert_eq!(check(&frame), expected);
        }
    }
}
