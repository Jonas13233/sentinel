//! SENTINEL: ein begrenztes BOOL-Programm pro Aufruf, Zustand beim Aufrufer.
//! Keine E/A, keine Heap-Allokation, keine Zeiger über die Aufrufgrenze hinweg.

mod dp_diagnosis;
mod fdl_diag_request;
mod fdl_reply;
mod fdl_setup;
mod fdl_zero;
mod kop_codec;
mod mapped_io;
mod modbus_codec;
mod mqtt_codec;
mod scan_analog;
mod scan_blocks;
mod scan_clock;
mod scan_dp;
mod scan_sfc;
mod station_image;
mod trace_codec;

const MAX_STATIONS: usize = 125;
const MAX_PROGRAM: usize = 65_536;
const MAX_EXPRESSION: usize = 256;
const MAX_LOCALS: usize = 256;
const MAX_POU: usize = 1024;
// 16 KOP-Netzwerke mit je 64 Rohwerten, 64 Kontaktflüssen und 16 Abschnitten.
const MAX_FLOW: usize = 16 * (64 * 2 + 16);

// Bits 31..16: Operation, 15..8: Stationsindex, 7..0: Bitnummer.
// 0/1 FALSE/TRUE, 2 Eingang, 3 NOT, 4 AND, 5 XOR, 6 OR, 7 Zuweisung.
// 8/9 Merker oder Stromfluss lesen/schreiben: Bits 15..0 sind der Index.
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
        let slot = (instruction & 65535) as usize;
        if !matches!(op, 2 | 7..=9) && slot != 0 {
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
                stack[depth] = *locals.get(slot).ok_or(())? != 0;
                depth += 1;
            }
            9 if depth == 1 => {
                *locals.get_mut(slot).ok_or(())? = u8::from(stack[0]);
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
    // SAFETY: identischer Puffervertrag, höchstens MAX_LOCALS Merker.
    unsafe { scan::<MAX_LOCALS, true>(code, len, inputs, outputs, count, memory, slots) }
}

/// Eigene BOOL-POUs: Merker, private Instanzen und temporäre Funktionszellen.
///
/// # Safety
/// Puffer wie bei sentinel_bool_scan_v2, bis zu MAX_POU Bytes für memory.
#[no_mangle]
pub unsafe extern "C" fn sentinel_pou_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    slots: usize,
) -> i32 {
    // SAFETY: identischer Puffervertrag, separates Limit für den gesamten Aufrufplan.
    unsafe { scan::<MAX_POU, true>(code, len, inputs, outputs, count, memory, slots) }
}

/// KOP/FUP: eigene Nullprobe; keine Eingangsmerker, nur Stromfluss.
///
/// # Safety
/// Puffer wie bei sentinel_bool_scan_v2, flow muss nur schreibbar sein.
#[no_mangle]
pub unsafe extern "C" fn sentinel_flow_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    flow: *mut u8,
    slots: usize,
) -> i32 {
    // SAFETY: READ_MEMORY=false wählt das reine Ausgabeabbild.
    unsafe { scan::<MAX_FLOW, false>(code, len, inputs, outputs, count, flow, slots) }
}

unsafe fn scan<const LIMIT: usize, const READ_MEMORY: bool>(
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
        || slots > LIMIT
        || (slots != 0 && memory.is_null())
        || !(1..=MAX_STATIONS).contains(&count)
    {
        return 1;
    }
    let mut next = [0; MAX_STATIONS];
    let mut pending = [0; LIMIT];
    if READ_MEMORY && slots != 0 {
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
    fn pou_late_error_keeps_prior_memory_and_output() {
        let code = [0x10000, 0x90000, 0x80000, 0x70000, 0x80001, 0x90000];
        let mut cell = 0;
        let mut output = 99;
        // SAFETY: disjunkte lokale Puffer, je eine Zelle und ein E/A-Wort.
        let rc = unsafe {
            sentinel_pou_scan_v1(code.as_ptr(), code.len(), &0, &mut output, 1, &mut cell, 1)
        };
        assert_eq!((rc, output, cell), (2, 99, 0));
    }

    #[test]
    fn pou_workspace_limit_and_previous_state() {
        let code = [0x803ff, 0x7000f, 0, 0x903ff];
        let mut memory = [1u8; MAX_POU + 1];
        let mut output = 99;
        for (size, expected) in [(MAX_POU + 1, 1), (MAX_POU - 1, 2), (MAX_POU, 0)] {
            // SAFETY: lokale, voneinander unabhängige Puffer der angegebenen Länge.
            let rc = unsafe {
                sentinel_pou_scan_v1(
                    code.as_ptr(),
                    code.len(),
                    &0,
                    &mut output,
                    1,
                    memory.as_mut_ptr(),
                    size,
                )
            };
            assert_eq!(rc, expected);
            assert_eq!(output, if rc == 0 { 32768 } else { 99 });
            assert_eq!(memory[MAX_POU - 1], u8::from(rc != 0));
            assert_eq!(memory[MAX_POU], 1);
        }
    }

    #[test]
    fn fresh_flow_is_not_initial_memory() {
        let code = [0x80000, 0x908ff, 0x808ff, 0x70000];
        let mut flow = [99; MAX_FLOW + 1];
        let mut output = 99;
        // SAFETY: alle Puffer sind disjunkt und ausreichend groß.
        for (size, expected) in [(MAX_FLOW + 1, 1), (MAX_FLOW - 1, 2), (MAX_FLOW, 0)] {
            let rc = unsafe {
                sentinel_flow_scan_v1(
                    code.as_ptr(),
                    code.len(),
                    &0,
                    &mut output,
                    1,
                    flow.as_mut_ptr(),
                    size,
                )
            };
            assert_eq!(rc, expected);
            assert_eq!(output, if rc == 0 { 0 } else { 99 });
            assert_eq!(flow[MAX_FLOW - 1], if rc == 0 { 0 } else { 99 });
            assert_eq!(flow[MAX_FLOW], 99);
        }
    }

    #[test]
    fn late_flow_error_leaves_both_buffers_untouched() {
        // Erst Slot 0 und Q0 berechnen, dann unzulässigen Slot 2 lesen.
        let code = [0x10000, 0x90000, 0x80000, 0x70000, 0x80002, 0x90001];
        let mut flow = [55, 66];
        let mut output = 99;
        // SAFETY: disjunkte lokale Puffer der angegebenen Länge.
        let rc = unsafe {
            sentinel_flow_scan_v1(
                code.as_ptr(),
                code.len(),
                &0,
                &mut output,
                1,
                flow.as_mut_ptr(),
                flow.len(),
            )
        };
        assert_eq!(rc, 2);
        assert_eq!(output, 99);
        assert_eq!(flow, [55, 66]);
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
