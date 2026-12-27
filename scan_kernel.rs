//! SENTINEL: ein begrenztes BOOL-Programm pro Aufruf, Zustand beim Aufrufer.
//! Keine E/A, keine Heap-Allokation, keine Zeiger über die Aufrufgrenze hinweg.

const MAX_STATIONS: usize = 125;
const MAX_PROGRAM: usize = 65_536;
const MAX_EXPRESSION: usize = 256;
const MAX_LOCALS: usize = 256;

// Bits 31..16: Operation, 15..8: Stationsindex, 7..0: Bitnummer.
// 0/1 FALSE/TRUE, 2 Eingang, 3 NOT, 4 AND, 5 XOR, 6 OR, 7 Zuweisung.
// 8/9 Merker lesen/schreiben: Bits 7..0 sind der Index im Arbeitsabbild.
fn evaluate(
    code: &[u32],
    inputs: &[u32],
    outputs: &mut [u32],
    locals: &mut [u8],
) -> Result<(), ()> {
    let mut stack = [false; MAX_EXPRESSION];
    let mut depth = 0;
    let mut steps = 0;
    for &instruction in code {
        let op = instruction >> 16;
        let station = ((instruction >> 8) & 255) as usize;
        let bit = instruction & 255;
        if op != 7 && op != 9 {
            steps += 1;
            if steps > MAX_EXPRESSION {
                return Err(());
            }
        }
        if op != 2 && op != 7 && (station != 0 || (op != 8 && op != 9 && bit != 0)) {
            return Err(());
        }
        match op {
            0..=2 => {
                stack[depth] = if op == 2 {
                    let word = inputs.get(station).ok_or(())?;
                    word & 1u32.checked_shl(bit).ok_or(())? != 0
                } else {
                    op == 1
                };
                depth += 1;
            }
            3 if depth > 0 => stack[depth - 1] = !stack[depth - 1],
            4..=6 if depth >= 2 => {
                depth -= 1;
                let rhs = stack[depth];
                match op {
                    4 => stack[depth - 1] &= rhs,
                    5 => stack[depth - 1] ^= rhs,
                    _ => stack[depth - 1] |= rhs,
                }
            }
            7 if depth == 1 && bit < 16 => {
                let out = outputs.get_mut(station).ok_or(())?;
                let mask = 1u32 << bit;
                if stack[0] {
                    *out |= mask;
                } else {
                    *out &= !mask;
                }
                depth = 0;
                steps = 0;
            }
            8 => {
                stack[depth] = *locals.get(bit as usize).ok_or(())? != 0;
                depth += 1;
            }
            9 if depth == 1 => {
                *locals.get_mut(bit as usize).ok_or(())? = u8::from(stack[0]);
                depth = 0;
                steps = 0;
            }
            _ => return Err(()),
        }
    }
    if depth == 0 {
        Ok(())
    } else {
        Err(())
    }
}

/// Erst nach vollständiger Auswertung wird das Ergebnis kopiert.
/// Rückgabe: 0 Erfolg, 1 ungültige Puffergrenzen, 2 ungültiges Programm.
///
/// # Safety
/// code und inputs müssen für len bzw. count ausgerichtete u32 lesbar sein.
/// outputs muss count ausgerichtete u32 umfassen und exklusiv schreibbar sein.
/// Alle drei Puffer müssen bis zur Rückkehr gültig und disjunkt bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_bool_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
) -> i32 {
    // SAFETY: gleicher Aufrufvertrag, keine Merker.
    unsafe { sentinel_bool_scan_v2(code, len, inputs, outputs, count, std::ptr::null_mut(), 0) }
}

/// BOOL-Scan mit optionalem Merkerabbild. Fehlercodes wie bei v1.
///
/// # Safety
/// Puffer wie bei sentinel_bool_scan_v1. Bei slots > 0 muss memory ein
/// disjunkter, exklusiver, les- und schreibbarer Puffer aus slots Bytes sein.
#[no_mangle]
pub unsafe extern "C" fn sentinel_bool_scan_v2(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    slots: usize,
) -> i32 {
    if code.is_null()
        || inputs.is_null()
        || outputs.is_null()
        || len > MAX_PROGRAM
        || slots > MAX_LOCALS
        || (slots != 0 && memory.is_null())
        || !(1..=MAX_STATIONS).contains(&count)
    {
        return 1;
    }
    let mut next = [0; MAX_STATIONS];
    let mut pending = [0; MAX_LOCALS];
    if slots != 0 {
        // SAFETY: exklusiver Puffer laut Vertrag; slots ist begrenzt.
        let current = unsafe { std::slice::from_raw_parts(memory, slots) };
        if current.iter().any(|&value| value > 1) {
            return 2;
        }
        pending[..slots].copy_from_slice(current);
    }
    // SAFETY: siehe Aufrufvertrag; die Längen wurden oben begrenzt.
    let code = unsafe { std::slice::from_raw_parts(code, len) };
    let inputs = unsafe { std::slice::from_raw_parts(inputs, count) };
    if evaluate(code, inputs, &mut next[..count], &mut pending[..slots]).is_err() {
        return 2;
    }
    // SAFETY: nächstes Abbild ist lokal, Ausgabepuffer gehört dem Aufrufer.
    unsafe { std::ptr::copy_nonoverlapping(next.as_ptr(), outputs, count) };
    if slots != 0 {
        // SAFETY: lokales Abbild, exklusiver Zielpuffer wie oben.
        unsafe { std::ptr::copy_nonoverlapping(pending.as_ptr(), memory, slots) };
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(code: &[u32], input: u32) -> (i32, u32) {
        let mut output = 99;
        // SAFETY: getrennte lokale Objekte, exakte Längen.
        let rc =
            unsafe { sentinel_bool_scan_v1(code.as_ptr(), code.len(), &input, &mut output, 1) };
        (rc, output)
    }

    #[test]
    fn memory_order_bounds_and_rollback() {
        let mut data = [0u8; MAX_LOCALS + 1];
        let mut run = |code: &[u32], size: usize, initial: u8| {
            let mut output = 99;
            data[255] = initial;
            // SAFETY: lokale, disjunkte Puffer mit geprüften Längen.
            assert!(size <= data.len());
            let rc = unsafe {
                sentinel_bool_scan_v2(
                    code.as_ptr(),
                    code.len(),
                    &0,
                    &mut output,
                    1,
                    data.as_mut_ptr(),
                    size,
                )
            };
            (rc, output, data[255])
        };
        let mut code = vec![0x10000, 0x900ff, 0x800ff, 0x70008];
        assert_eq!(run(&code, 256, 0), (0, 256, 1));
        assert_eq!(run(&code, 257, 0), (1, 99, 0));
        assert_eq!(run(&code, 255, 0), (2, 99, 0));
        assert_eq!(run(&code, 256, 2), (2, 99, 2));
        code.push(0x80100);
        assert_eq!(run(&code, 256, 0), (2, 99, 0));
    }

    #[test]
    fn reject_invalid_buffer_bounds() {
        let code = [0u32, 0x70000];
        let inputs = [0u32; MAX_STATIONS + 1];
        let mut outputs = [99u32; MAX_STATIONS + 1];
        for count in [0, MAX_STATIONS + 1] {
            // SAFETY: disjunkte lokale Puffer mit mindestens count Plätzen.
            let result = unsafe {
                sentinel_bool_scan_v1(
                    code.as_ptr(),
                    code.len(),
                    inputs.as_ptr(),
                    outputs.as_mut_ptr(),
                    count,
                )
            };
            assert_eq!(result, 1);
            assert_eq!(outputs, [99; MAX_STATIONS + 1]);
        }
    }

    #[test]
    fn highest_bits_and_last_writer() {
        assert_eq!(run(&[0x2001f, 0x7000f], 1 << 31), (0, 32768));
        assert_eq!(run(&[0x10000, 0x70000, 0, 0x70000], 0), (0, 0));
        assert_eq!(run(&[], 0), (0, 0));
    }

    #[test]
    fn never_commit_a_partial_image() {
        for bad in [
            1,
            0x30000,
            0x40000,
            0x50000,
            0x60000,
            0x70000,
            0x80000,
            0x20020,
            0x20100,
            0x10000,
            u32::MAX,
        ] {
            assert_eq!(run(&[0, 0x70000, bad], 0), (2, 99));
        }
        for bad in [0x70100, 0x70010, 0x20020, 0x30001] {
            assert_eq!(run(&[0, bad], 0), (2, 99));
        }
    }

    #[test]
    fn step_limits() {
        let mut expression = vec![0x30000; 256];
        expression[0] = 0;
        expression.push(0x70000);
        assert_eq!(run(&expression, 0), (0, 1));
        expression.insert(1, 0x30000);
        assert_eq!(run(&expression, 0), (2, 99));
        let mut largest = [0, 0x70000].repeat(MAX_PROGRAM / 2);
        assert_eq!(run(&largest, 0), (0, 0));
        largest.push(0);
        assert_eq!(run(&largest, 0), (1, 99));
    }
}
