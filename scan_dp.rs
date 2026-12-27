//! Geordnete ET-200L-Eingangsbytes und BOOL-Programm in einem Aufruf.
//! Beide Wortabbilder sind privat berechnet, kein Ausgangstreiber.

use crate::{evaluate, MAX_PROGRAM};

const LIMIT: usize = 32;

fn decode(widths: &[u8], mut data: &[u8], inputs: &mut [u32]) -> Result<(), ()> {
    for (&width, word) in widths.iter().zip(inputs) {
        let n = usize::from(width);
        if !matches!(n, 2 | 4) || data.len() < n {
            return Err(());
        }
        let mut bytes = [0; 4];
        bytes[..n].copy_from_slice(&data[..n]);
        *word = u32::from_le_bytes(bytes);
        data = &data[n..];
    }
    if data.is_empty() {
        Ok(())
    } else {
        Err(())
    }
}

fn run(code: &[u32], widths: &[u8], data: &[u8], image: &mut [u32]) -> Result<(), ()> {
    let (inputs, outputs) = image.split_at_mut(widths.len());
    decode(widths, data, inputs)?;
    // Nur I-Lesezugriffe der passenden Breite und ein Schreiber je Q-Bit
    // kombinierter Stationen. Kein Zugriff auf Merker oder FB-Speicher.
    let mut written = [0_u16; LIMIT];
    for &instruction in code {
        let index = ((instruction >> 8) & 255) as usize;
        let bit = instruction & 255;
        match instruction >> 16 {
            2 if bit >= u32::from(*widths.get(index).ok_or(())?) * 8 => return Err(()),
            7 => {
                if widths.get(index) != Some(&2) {
                    return Err(());
                }
                let mask = 1_u16.checked_shl(bit).ok_or(())?;
                if written[index] & mask != 0 {
                    return Err(());
                }
                written[index] |= mask;
            }
            _ => {}
        }
    }
    evaluate(code, inputs, outputs, &mut [])
}

/// 0: vollständig, 1: ungültige Puffer, 2: ungültiges Abbild oder Programm.
/// Ergebnis: zuerst count IW, dann count berechnete QW in derselben Reihenfolge.
///
/// # Safety
/// code muss für len ausgerichtete u32, widths und data für count bzw. bytes
/// Bytes lesbar sein. result muss für capacity ausgerichtete u32 exklusiv
/// beschreibbar sein. Alle Speicherbereiche müssen bis zur Rückkehr gültig sein.
#[no_mangle]
pub unsafe extern "C" fn sentinel_dp_scan_v1(
    code: *const u32,
    len: usize,
    widths: *const u8,
    count: usize,
    data: *const u8,
    bytes: usize,
    result: *mut u32,
    capacity: usize,
) -> i32 {
    if code.is_null()
        || widths.is_null()
        || data.is_null()
        || result.is_null()
        || !(1..=MAX_PROGRAM).contains(&len)
        || !(1..=LIMIT).contains(&count)
        || !(2 * count..=4 * count).contains(&bytes)
        || capacity != count * 2
    {
        return 1;
    }
    let code = unsafe { std::slice::from_raw_parts(code, len) };
    let widths = unsafe { std::slice::from_raw_parts(widths, count) };
    let data = unsafe { std::slice::from_raw_parts(data, bytes) };
    let mut image = [0; 2 * LIMIT];
    if run(code, widths, data, &mut image[..capacity]).is_err() {
        return 2;
    }
    unsafe { std::ptr::copy_nonoverlapping(image.as_ptr(), result, capacity) };
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    const I31: u32 = (2 << 16) | (1 << 8) | 31;
    const Q15: u32 = (7 << 16) | 15;

    fn check(code: &[u32], widths: &[u8], bytes: &[u8], size: usize) -> i32 {
        let mut result = [99; 2 * LIMIT];
        let status = unsafe {
            sentinel_dp_scan_v1(
                code.as_ptr(),
                code.len(),
                widths.as_ptr(),
                widths.len(),
                bytes.as_ptr(),
                bytes.len(),
                result.as_mut_ptr(),
                size,
            )
        };
        if status != 0 {
            assert_eq!(result, [99; 2 * LIMIT]);
        } else {
            assert_eq!(&result[..4], &[0x1234, 0x80000001, 32768, 0]);
        }
        status
    }

    #[test]
    fn exact_bytes_and_limits() {
        let code = [I31, Q15];
        let data = [52, 18, 1, 0, 0, 128];
        assert_eq!(check(&code, &[2, 4], &data, 4), 0);
        assert_eq!(check(&code, &[2, 4], &data[..5], 4), 2);
        assert_eq!(check(&code, &[2, 2], &data, 4), 2);
        assert_eq!(check(&code, &[3, 3], &data, 4), 2);
        assert_eq!(check(&code, &[2, 4], &data, 3), 1);
        assert_eq!(check(&code, &[2; 33], &[0; 66], 64), 1);
        assert_eq!(check(&code, &[], &[], 0), 1);
        assert_eq!(check(&[], &[2, 4], &data, 4), 1);
    }

    #[test]
    fn null_buffers_and_oversized_program() {
        let code = [I31, Q15];
        let widths = [2, 4];
        let data = [0; 6];
        let mut result = [99; 4];
        let call = |c, w, d, r| unsafe { sentinel_dp_scan_v1(c, 2, w, 2, d, 6, r, 4) };
        let (c, w, d, r) = (
            code.as_ptr(),
            widths.as_ptr(),
            data.as_ptr(),
            result.as_mut_ptr(),
        );
        assert_eq!(call(std::ptr::null(), w, d, r), 1);
        assert_eq!(call(c, std::ptr::null(), d, r), 1);
        assert_eq!(call(c, w, std::ptr::null(), r), 1);
        assert_eq!(call(c, w, d, std::ptr::null_mut()), 1);
        assert_eq!(result, [99; 4]);
        assert_eq!(check(&vec![1; MAX_PROGRAM + 1], &widths, &data, 4), 1);
    }

    #[test]
    fn reject_invalid_ports_and_late_errors() {
        for code in [
            vec![I31, Q15, 1, Q15],
            vec![I31, Q15, 1, Q15 + 256],
            vec![I31, Q15 + 1],
            vec![I31 + 1, Q15],
            vec![I31 + 256, Q15],
            vec![(2 << 16) | 16, Q15],
            vec![I31, Q15, 1],
            vec![I31, Q15, 1, 9 << 16],
        ] {
            assert_eq!(check(&code, &[2, 4], &[255; 6], 4), 2);
        }
    }
}
