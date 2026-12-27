//! Ein Modbus-TCP-Telegramm, nur FC04. Kein Transport und kein Zugriff auf die Runtime.

const MAX_ADU: usize = 260;
const ROW: usize = 6; // Adresse, IW und Soll-QW als drei native u16.
const MAX_IMAGE: usize = 125 * ROW;
const NEED_IMAGE: i32 = 0;
const BAD_ABI: i32 = -5;

fn read(image: &[u8], start: usize, count: usize, out: &mut [u8]) -> Result<(), u8> {
    let (rows, tail) = image.as_chunks::<ROW>();
    if image.len() > MAX_IMAGE || !tail.is_empty() {
        return Err(4);
    }
    let mut stations = [None; 126];
    for row in rows {
        let address = u16::from_ne_bytes([row[0], row[1]]) as usize;
        if address >= stations.len() || address == 2 || stations[address].is_some() {
            return Err(4);
        }
        stations[address] = Some(row);
    }
    // Erst das gesamte Abbild prüfen, auch Stationen außerhalb des Lesebereichs.
    if start + count > 252
        || stations[start / 2..=(start + count - 1) / 2]
            .iter()
            .any(Option::is_none)
    {
        return Err(2);
    }
    for (i, dst) in out
        .as_chunks_mut::<2>()
        .0
        .iter_mut()
        .take(count)
        .enumerate()
    {
        let reg = start + i;
        let row = stations[reg / 2].ok_or(2)?;
        let offset = 2 + 2 * (reg % 2);
        *dst = u16::from_ne_bytes([row[offset], row[offset + 1]]).to_be_bytes();
    }
    Ok(())
}

fn reply(adu: &[u8], image: Option<&[u8]>, out: &mut [u8]) -> i32 {
    if adu.len() < 6 {
        return -1;
    }
    let length = u16::from_be_bytes([adu[4], adu[5]]) as usize;
    if adu[2..4] != [0, 0] || !(2..=254).contains(&length) {
        return -2;
    }
    if adu.len() != 6 + length {
        return -3;
    }
    let function = adu[7];
    if !(1..=127).contains(&function) {
        return -4;
    }
    let error = if function != 4 {
        1
    } else if length != 6 {
        3
    } else {
        let start = u16::from_be_bytes([adu[8], adu[9]]) as usize;
        let count = u16::from_be_bytes([adu[10], adu[11]]) as usize;
        if !(1..=125).contains(&count) {
            3
        } else if start + count > 65536 {
            2
        } else if let Some(words) = image {
            match read(words, start, count, &mut out[9..]) {
                Err(code) => code,
                Ok(()) => {
                    out[..8].copy_from_slice(&adu[..8]);
                    out[5] = (3 + 2 * count) as u8;
                    out[8] = (2 * count) as u8;
                    return (9 + 2 * count) as i32;
                }
            }
        } else {
            return NEED_IMAGE;
        }
    };
    out[..7].copy_from_slice(&adu[..7]);
    out[5] = 3;
    out[7] = function | 0x80;
    out[8] = error;
    9
}

/// Antwortlänge, 0 (ein Abbild anfordern), -1..-4 (Protokoll) oder -5 (ABI).
/// Nullzeiger für das Abbild: erst prüfen. Unvollständige Zeilen ergeben Exception 04.
///
/// # Safety
/// Eingaben müssen für die übergebenen Bytezahlen lesbar, der Ausgabepuffer
/// exklusiv beschreibbar sein. Nur die zurückgegebene Antwortlänge verwenden.
#[no_mangle]
pub unsafe extern "C" fn sentinel_modbus_reply_v1(
    request: *const u8,
    size: usize,
    image: *const u8,
    bytes: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if request.is_null() || size > MAX_ADU || output.is_null() || capacity != MAX_ADU {
        return BAD_ABI;
    }
    let words = if image.is_null() && bytes == 0 {
        None
    } else if image.is_null() {
        return BAD_ABI;
    } else if bytes <= MAX_IMAGE {
        Some(unsafe { std::slice::from_raw_parts(image, bytes) })
    } else {
        return BAD_ABI;
    };
    let adu = unsafe { std::slice::from_raw_parts(request, size) };
    let out = unsafe { std::slice::from_raw_parts_mut(output, MAX_ADU) };
    reply(adu, words, out)
}

#[cfg(test)]
mod tests {
    use super::*;

    const QUERY: [u8; 12] = [18, 52, 0, 0, 0, 6, 255, 4, 0, 8, 0, 1];

    #[test]
    fn fc04_and_errors() {
        let mut out = [0; MAX_ADU];
        let row = [4_u16, 10, 0xffff].map(u16::to_ne_bytes).concat();
        assert_eq!(reply(&QUERY, None, &mut out), NEED_IMAGE);
        assert_eq!(reply(&QUERY, Some(&row), &mut out), 11);
        assert_eq!(&out[..11], &[18, 52, 0, 0, 0, 5, 255, 4, 2, 0, 10]);
        for invalid in [row.repeat(2), row[..5].to_vec(), vec![0; MAX_IMAGE + ROW]] {
            assert_eq!(reply(&QUERY, Some(&invalid), &mut out), 9);
            assert_eq!(&out[7..9], &[0x84, 4]);
        }
        let mut write = QUERY;
        write[7] = 6;
        assert_eq!(reply(&write, None, &mut out), 9);
        assert_eq!(&out[7..9], &[0x86, 1]);
    }

    #[test]
    fn abi_limits() {
        let mut out = [0; MAX_ADU];
        let null = std::ptr::null();
        let mut call = |request, size, bytes, capacity| unsafe {
            sentinel_modbus_reply_v1(request, size, null, bytes, out.as_mut_ptr(), capacity)
        };
        let q = QUERY.as_ptr();
        assert_eq!(call(null, 0, 0, MAX_ADU), BAD_ABI);
        assert_eq!(call(q, QUERY.len(), 0, MAX_ADU - 1), BAD_ABI);
        assert_eq!(call(q, QUERY.len(), 2, MAX_ADU), BAD_ABI);
        assert_eq!(call(q, QUERY.len(), 0, MAX_ADU), NEED_IMAGE);
        let large = [0; MAX_IMAGE + 1];
        assert_eq!(call(large.as_ptr(), MAX_ADU + 1, 0, MAX_ADU), BAD_ABI);
        unsafe {
            assert_eq!(
                sentinel_modbus_reply_v1(q, QUERY.len(), null, 0, std::ptr::null_mut(), MAX_ADU),
                BAD_ABI
            );
            assert_eq!(
                sentinel_modbus_reply_v1(
                    q,
                    QUERY.len(),
                    large.as_ptr(),
                    large.len(),
                    out.as_mut_ptr(),
                    MAX_ADU
                ),
                BAD_ABI
            );
        }
        assert_eq!(out, [0; MAX_ADU]);
    }
}
