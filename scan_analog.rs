//! Ganzzahl-Skalierer und PID-Regler des Simulators. Keine Gerätezugriffe.
use super::{
    evaluate,
    scan_blocks::{self, timed},
    MAX_LOCALS, MAX_POU, MAX_STATIONS,
};

const BLOCKS: usize = 64;
const RECORD: usize = 25;
const MAX_IMAGE: usize = MAX_LOCALS + BLOCKS * (3 + RECORD) + 1;
const MAX_POU_IMAGE: usize = MAX_POU + BLOCKS * (3 + RECORD) + 2;
const UNIT: i64 = 1_000_000;

fn scale(raw: u32, params: &[u32]) -> Result<(u16, bool), ()> {
    let &[lo, hi, a, b] = params else {
        return Err(());
    };
    if lo >= hi || raw > 65535 || params.iter().any(|&v| v > 65535) {
        return Err(());
    }
    if !(lo..=hi).contains(&raw) {
        return Ok((0, false));
    }
    let width = u64::from(hi - lo);
    let sum = u64::from((hi - raw) * a + (raw - lo) * b);
    Ok((((2 * sum + width) / (2 * width)) as u16, true))
}

fn pid(
    state: &mut [u8],
    flags: &mut [u8],
    params: &[u32],
    enable: bool,
    measurement: Option<u16>,
    now: u64,
) -> Result<(), ()> {
    let &[sp, kp, ki, kd, ts, maximum] = params else {
        return Err(());
    };
    if params.iter().any(|&v| v > 65535) || !(10..=60_000).contains(&ts) || maximum == 0 {
        return Err(());
    }
    let valid = flags[0] != 0;
    let last = u64::from_le_bytes(state[15..23].try_into().map_err(|_| ())?);
    let previous = u16::from_le_bytes([state[23], state[24]]);
    let saved = i64::from_le_bytes(state[7..15].try_into().map_err(|_| ())?);
    let ceiling = i64::from(maximum) * UNIT;
    let armed = state[6] != 0;
    let out = u16::from_le_bytes([state[0], state[1]]);
    let error = i32::from_le_bytes(state[2..6].try_into().map_err(|_| ())?);
    if state[6] > 1
        || last > now
        || !(0..=ceiling).contains(&saved)
        || (valid && !armed)
        || u32::from(out) > maximum
        || (valid && error != sp as i32 - i32::from(previous))
        || (armed && flags[2] != 0)
        || (!valid
            && (flags[1] != 0
                || out != 0
                || error != 0
                || saved != 0
                || last != 0
                || previous != 0))
    {
        return Err(());
    }
    if !enable {
        state.fill(0);
        state[6] = 1;
        flags.fill(0);
        return Ok(());
    }
    if !armed {
        return Ok(());
    }
    let period = u64::from(ts) * 1_000_000;
    let Some(pv) = measurement.filter(|_| !valid || now - last <= 3 * period) else {
        state.fill(0);
        flags.copy_from_slice(&[0, 0, 1]);
        return Ok(());
    };
    if valid && now - last < period {
        return Ok(());
    }

    // Größter Betrag vor Division: 65535² * 10⁶, auch die Summe passt in i64.
    let error = i64::from(sp) - i64::from(pv);
    let p = i64::from(kp) * error * 1000;
    let (d, integral) = if valid {
        let d = -i64::from(kd) * (i64::from(pv) - i64::from(previous)) * UNIT / i64::from(ts);
        let candidate = (saved + i64::from(ki) * error * i64::from(ts)).clamp(0, ceiling);
        let sum = p + d + candidate;
        let hold = (sum > ceiling && error > 0) || (sum < 0 && error < 0);
        (d, if hold { saved } else { candidate })
    } else {
        (0, 0)
    };
    let raw = p + d + integral;
    let bounded = raw.clamp(0, ceiling);
    let out = ((bounded + UNIT / 2) / UNIT) as u16;
    flags.copy_from_slice(&[1, u8::from(raw != bounded), 0]);
    state[..2].copy_from_slice(&out.to_le_bytes());
    state[2..6].copy_from_slice(&(error as i32).to_le_bytes());
    state[7..15].copy_from_slice(&integral.to_le_bytes());
    state[15..23].copy_from_slice(&now.to_le_bytes());
    state[23..].copy_from_slice(&pv.to_le_bytes());
    Ok(())
}

fn run_plan<const MIXED: bool, const FRAMES: bool>(
    plan: &[u32],
    inputs: &[u32],
    outputs: &mut [u32],
    image: &mut [u8],
    now: u64,
) -> Result<(), ()> {
    let (persistent, plan) = if FRAMES {
        let (&keep, tail) = plan.split_first().ok_or(())?;
        (keep as usize, tail)
    } else {
        (0, plan)
    };
    let &[n, locals, words, ref body @ ..] = plan else {
        return Err(());
    };
    let (count, locals, words) = (n as usize, locals as usize, words as usize);
    if !(1..=BLOCKS).contains(&count)
        || locals > if FRAMES { MAX_POU } else { MAX_LOCALS }
        || persistent > locals
        || words > outputs.len()
        || body.len() < 2 * words
        || image.len() != locals + count * (3 + RECORD) + 1 + usize::from(MIXED)
    {
        return Err(());
    }
    // Zwei Maskenwörter kennzeichnen Standard-FBs in Aufrufreihenfolge.
    // Nur ihr Q darf vor dem Aufruf (also aus dem vorigen Scan) gelesen werden.
    let (standard, body) = if MIXED {
        let &[lo, hi, ref tail @ ..] = body else {
            return Err(());
        };
        let mask = u64::from(lo) | (u64::from(hi) << 32);
        if (mask == 0 && !FRAMES)
            || mask.count_ones() as usize >= count
            || (count < 64 && mask >> count != 0)
            || tail.len() < 2 * words
        {
            return Err(());
        }
        (mask, tail)
    } else {
        (0, body)
    };
    let is_standard = |i: usize| standard & (1u64 << i) != 0;
    let (targets, mut rest) = body.split_at(2 * words);
    let en = locals + count * 3;
    let mut reserved = [false; MAX_STATIONS];
    for i in 0..words {
        let target = targets[2 * i + 1] as usize;
        let source = targets[2 * i] as usize;
        if source >= count || is_standard(source) || target >= outputs.len() || reserved[target] {
            return Err(());
        }
        reserved[target] = true;
    }
    // Hilfszellen nur in der Reihenfolge Signal, ggf. Reset, beschreiben.
    let check_segment = |code: &[u32], prior: usize, pins: usize| {
        let mut written = 0;
        for &op in code {
            let slot = (op & 65535) as usize;
            match op >> 16 {
                7 if written != 0 || reserved.get(slot >> 8).copied().unwrap_or(true) => {
                    return Err(())
                }
                8 if slot >= locals => {
                    if slot >= en {
                        return Err(());
                    }
                    let block = (slot - locals) / 3;
                    if is_standard(block) {
                        if slot != locals + 3 * block {
                            return Err(());
                        }
                    } else if block >= prior {
                        return Err(());
                    }
                }
                9 if slot >= locals || written != 0 => {
                    if written >= pins || slot != en + written {
                        return Err(());
                    }
                    written += 1;
                }
                _ => {}
            }
        }
        if written == pins {
            Ok(())
        } else {
            Err(())
        }
    };
    let (bits, records) = image.split_at_mut(en + 1 + usize::from(MIXED));
    if bits.iter().any(|&v| v > 1) {
        return Err(());
    }
    if FRAMES {
        bits[persistent..locals].fill(0);
    }
    let mut measurements = [None; BLOCKS];
    let mut values = [0u16; BLOCKS];
    for i in 0..count {
        let &[len, kind, source, ref tail @ ..] = rest else {
            return Err(());
        };
        let len = len as usize;
        let (size, pins) = match (is_standard(i), kind) {
            (false, 1) => (4, 0),
            (false, 2) => (6, 1),
            (true, 5 | 6) => (0, 2), // CTU / CTD
            (true, 3..=9) => (0, 1),
            _ => return Err(()),
        };
        if size > tail.len() || len > tail.len() - size {
            return Err(());
        }
        let (params, body) = tail.split_at(size);
        check_segment(&body[..len], i, pins)?;
        bits[en..].fill(0);
        evaluate(&body[..len], inputs, outputs, bits)?;
        rest = &body[len..];
        let enable = bits[en] != 0;
        let reset = MIXED && bits[en + 1] != 0;
        let flags = &mut bits[locals + 3 * i..locals + 3 * i + 3];
        let state = &mut records[i * RECORD..(i + 1) * RECORD];
        if kind == 1 {
            let raw = *inputs.get(source as usize).ok_or(())?;
            let (value, valid) = scale(raw, params)?;
            measurements[i] = Some(valid.then_some(value));
            state.fill(0);
            state[..2].copy_from_slice(&value.to_le_bytes());
            state[2..4].copy_from_slice(&(raw as u16).to_le_bytes());
            flags.copy_from_slice(&[u8::from(valid), 0, 0]);
        } else if kind == 2 {
            let pv = measurements
                .get(source as usize)
                .copied()
                .flatten()
                .ok_or(())?;
            pid(state, flags, params, enable, pv, now)?;
        } else {
            let (record, padding) = state.split_at_mut(scan_blocks::RECORD);
            if flags[1..] != [0, 0] || padding.iter().any(|&v| v != 0) {
                return Err(());
            }
            flags[0] = u8::from(scan_blocks::advance(
                kind - 2,
                source,
                enable,
                reset,
                now,
                record,
            )?);
            continue;
        }
        values[i] = u16::from_le_bytes([state[0], state[1]]);
    }
    check_segment(rest, count, 0)?;
    evaluate(rest, inputs, outputs, bits)?;
    if FRAMES {
        bits[persistent..locals].fill(0);
        bits[en..].fill(0);
    }
    for i in 0..words {
        outputs[targets[2 * i + 1] as usize] = u32::from(values[targets[2 * i] as usize]);
    }
    Ok(())
}

/// Fehlercodes und Puffervertrag wie sentinel_blocks_scan_v1.
///
/// # Safety
/// code und inputs müssen für len bzw. count ausgerichtete u32 lesbar sein.
/// outputs muss count ausgerichtete u32 exklusiv schreibbar umfassen.
/// memory muss für size Bytes exklusiv les- und schreibbar sein.
/// Alle Puffer müssen bis zur Rückkehr gültig und paarweise disjunkt bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_analog_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    size: usize,
    now: u64,
) -> i32 {
    // SAFETY: gleicher Puffervertrag; eigener Höchstwert und Plan.
    unsafe {
        timed::<MAX_IMAGE>(
            (code, len),
            inputs,
            outputs,
            count,
            (memory, size),
            now,
            run_plan::<false, false>,
        )
    }
}

/// Gemischter Plan mit zusätzlicher Standard-FB-Maske und zweiter Pin-Hilfszelle.
///
/// # Safety
/// Gleiche Puffer- und Lebensdauerbedingungen wie sentinel_analog_scan_v1.
#[no_mangle]
pub unsafe extern "C" fn sentinel_mixed_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    size: usize,
    now: u64,
) -> i32 {
    // SAFETY: identischer Puffervertrag; zusätzliche Hilfszelle für R/LD.
    unsafe {
        timed::<{ MAX_IMAGE + 1 }>(
            (code, len),
            inputs,
            outputs,
            count,
            (memory, size),
            now,
            run_plan::<true, false>,
        )
    }
}

/// Eigene BOOL-Frames mit Analog- und optionalen Standardbausteinen.
/// Erstes Wort: dauerhafte BOOL-Zellen. Beide Maskenwörter sind immer vorhanden.
///
/// # Safety
/// Gleiche Puffer- und Lebensdauerbedingungen wie sentinel_analog_scan_v1.
#[no_mangle]
pub unsafe extern "C" fn sentinel_pou_analog_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    size: usize,
    now: u64,
) -> i32 {
    // SAFETY: identischer Puffervertrag; eigene Grenze für die BOOL-Frames.
    unsafe {
        timed::<MAX_POU_IMAGE>(
            (code, len),
            inputs,
            outputs,
            count,
            (memory, size),
            now,
            run_plan::<true, true>,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scale_extremes_and_descending_tie() {
        assert_eq!(scale(65535, &[0, 65535, 65535, 65535]), Ok((65535, true)));
        assert_eq!(scale(1, &[0, 2, 65535, 0]), Ok((32768, true)));
        assert_eq!(scale(0, &[1, 2, 0, 1]), Ok((0, false)));
        assert!(scale(0, &[0, 0, 0, 1]).is_err());
        assert!(scale(65536, &[0, 65535, 0, 1]).is_err());
    }

    #[test]
    fn maximum_gains_and_time() {
        let mut state = [0; RECORD];
        let mut flags = [0; 3];
        let params = [65535, 65535, 65535, 65535, 60000, 65535];
        let start = u64::MAX - 60_000_000_000;
        pid(&mut state, &mut flags, &params, false, None, start).unwrap();
        pid(&mut state, &mut flags, &params, true, Some(65535), start).unwrap();
        pid(&mut state, &mut flags, &params, true, Some(0), u64::MAX).unwrap();
        assert_eq!(flags, [1, 1, 0]);
        assert_eq!(&state[..2], &[255, 255]);
        assert_eq!(&state[7..15], &[0; 8]); // Anti-Windup
        assert!(pid(&mut state, &mut flags, &params, true, Some(0), start).is_err());
    }

    #[test]
    fn no_repeated_word_or_conflicting_bit_or_flag_writers() {
        let mut image = [0; 29];
        let mut outputs = [0; 2];
        for code in [
            [1, 0, 2, 0, 0, 0, 0, 0, 1, 0, 0, 65535, 0, 10000],
            [1, 0, 1, 0, 0, 0, 1, 0, 0, 65535, 0, 10000, 0x10000, 0x70000],
            [1, 0, 1, 0, 0, 0, 1, 0, 0, 65535, 0, 10000, 0, 0x90000],
        ] {
            assert!(run_plan::<false, false>(&code, &[0, 0], &mut outputs, &mut image, 0).is_err());
        }
    }

    #[test]
    fn mixed_scale_and_counter_invalid_plans_leave_both_images_unchanged() {
        // SCALE.VALID -> CTU.CU, kein Reset, SCALE.VALUE -> QW.
        let code = [
            2, 0, 1, 2, 0, 0, 0, 0, 1, 0, 0, 65535, 0, 10000, 4, 5, 9, 0x80000, 0x90006, 0, 0x90007,
        ];
        let invoke = |plan: &[u32], image: &mut [u8]| {
            let mut out = 777;
            // SAFETY: disjunkte lokale Puffer mit korrekten Längen.
            let rc = unsafe {
                sentinel_mixed_scan_v1(
                    plan.as_ptr(),
                    plan.len(),
                    &65535,
                    &mut out,
                    1,
                    image.as_mut_ptr(),
                    image.len(),
                    0,
                )
            };
            (rc, out)
        };
        let mut image = [0; 8 + 2 * RECORD];
        assert_eq!(invoke(&code, &mut image), (0, 10000));
        assert_eq!(image[8 + RECORD + 1], 1);
        for (index, bad) in [
            (0, 65),
            (3, 0),
            (3, 1),
            (3, 3),
            (4, 1),
            (5, 1),
            (14, u32::MAX),
            (15, 2),
            (15, 10),
            (16, 65536),
            (17, 0x80004),
            (17, 0x80006),
            (18, 0x90003),
            (18, 0x90007),
            (20, 0x90006),
        ] {
            let mut broken = code;
            broken[index] = bad;
            let mut pending = image;
            assert_eq!(invoke(&broken, &mut pending), (2, 777));
            assert_eq!(pending, image);
        }
        for size in 0..code.len() {
            assert_eq!(invoke(&code[..size], &mut image.clone()), (2, 777));
        }
        for i in [4, 8 + RECORD + 1, 8 + RECORD + scan_blocks::RECORD] {
            let mut broken = image;
            broken[i] = 10;
            let mut pending = broken;
            assert_eq!(invoke(&code, &mut pending), (2, 777));
            assert_eq!(pending, broken);
        }
    }

    #[test]
    fn pou_scratch_is_fresh_and_flags_cannot_be_overwritten() {
        // Zelle 0 bleibt, Zelle 1 ist temporär; SCALE.VALID liegt auf 2.
        let code = [
            1, 1, 2, 0, 0, 0, 2, 1, 0, 0, 65535, 0, 10000, 0x80001, 0x70000, 0x80002, 0x90001,
            0x80001, 0x90000,
        ];
        let mut image = [0; 7 + RECORD];
        image[1] = 1;
        let mut outputs = [0];
        run_plan::<true, true>(&code, &[65535], &mut outputs, &mut image, 0).unwrap();
        assert_eq!(outputs, [0]);
        assert_eq!(image[..7], [1, 0, 1, 0, 0, 0, 0]);
        for (i, bad) in [(0, 3), (4, 1), (5, 1), (13, 0x80002), (16, 0x90002)] {
            let mut invalid = code;
            invalid[i] = bad;
            assert!(run_plan::<true, true>(&invalid, &[1], &mut outputs, &mut image, 0).is_err());
        }
    }

    #[test]
    fn pou_abi_bounds_and_late_error_preserve_both_images() {
        let invoke = |plan: &[u32], image: &mut [u8]| {
            let mut output = 123;
            // SAFETY: disjunkte lokale Puffer mit den angegebenen Längen.
            let rc = unsafe {
                sentinel_pou_analog_scan_v1(
                    plan.as_ptr(),
                    plan.len(),
                    &65535,
                    &mut output,
                    1,
                    image.as_mut_ptr(),
                    image.len(),
                    0,
                )
            };
            (rc, output)
        };
        let mut code = vec![1024, 1, 1024, 1, 0, 0, 0, 0, 0, 1, 0, 0, 65535, 0, 10000];
        let mut image = [0; MAX_POU + 5 + RECORD];
        assert_eq!(invoke(&code, &mut image), (0, 10000));
        let mut full = code.clone();
        full.extend([0, 0x30000, 0x903ff]); // NOT FALSE in die letzte dauerhafte Zelle.
        while full.len() < 65_536 {
            full.extend([0x803ff, 0x903ff]);
        }
        assert_eq!(invoke(&full, &mut image), (0, 10000));
        assert_eq!(image[1023], 1);
        full.push(0);
        assert_eq!(invoke(&full, &mut image), (1, 123));
        assert_eq!(invoke(&code, &mut [0; MAX_POU_IMAGE + 1]), (1, 123));
        for len in 0..code.len() {
            assert_eq!(invoke(&code[..len], &mut image), (2, 123));
        }
        code[2] = 1025;
        assert_eq!(invoke(&code, &mut [0; MAX_POU + 6 + RECORD]), (2, 123));
        code[2] = 1024;
        code[14] = 20000;
        code.push(0x80000); // Unvollständige letzte Zuweisung nach SCALE.
        let old = image;
        assert_eq!(invoke(&code, &mut image), (2, 123));
        assert_eq!(image, old);
    }

    #[test]
    fn malformed_plan_or_record_is_not_committed() {
        let code = [
            2, 0, 1, 1, 0, 0, 1, 0, 0, 65535, 0, 10000, 2, 2, 0, 5000, 1000, 500, 10, 100, 10000,
            0x10000, 0x90006,
        ];
        let mut memory = [0; 7 + 2 * RECORD];
        memory[7 + RECORD + 6] = 1;
        let invoke = |plan: &[u32], image: &mut [u8]| {
            let mut out = 111;
            // SAFETY: disjunkte lokale Puffer mit korrekten Längen.
            let result = unsafe {
                sentinel_analog_scan_v1(
                    plan.as_ptr(),
                    plan.len(),
                    &0,
                    &mut out,
                    1,
                    image.as_mut_ptr(),
                    image.len(),
                    0,
                )
            };
            (result, out)
        };
        assert_eq!(invoke(&code, &mut memory.clone()), (0, 5000));
        for (i, bad) in [
            (0, 65),
            (4, 1),
            (5, u32::MAX),
            (7, 1),
            (14, 1),
            (19, 0),
            (20, 0),
            (22, 0x9ffff),
        ] {
            let mut plan = code;
            plan[i] = bad;
            let mut before = memory;
            assert_eq!(invoke(&plan, &mut before), (2, 111));
            assert_eq!(before, memory);
        }
        for (i, bad) in [
            (0, 3),
            (7 + RECORD, 1),
            (7 + RECORD + 6, 2),
            (7 + RECORD + 14, 255),
        ] {
            let mut before = memory;
            before[i] = bad;
            let mut image = before;
            assert_eq!(invoke(&code, &mut image), (2, 111));
            assert_eq!(before, image);
        }
    }
}
