//! Standard-FBs mit gemeinsamer Scanzeit. Alle Daten gehören dem Aufrufer.
use super::{evaluate, MAX_LOCALS, MAX_POU, MAX_PROGRAM, MAX_STATIONS};

const MAX_BLOCKS: usize = 64;
pub(super) const RECORD: usize = 13; // Flags, ET oder CV (u32), Startzeit (u64), little endian
const MAX_IMAGE: usize = MAX_LOCALS + MAX_BLOCKS + 2 + MAX_BLOCKS * RECORD;
const MAX_POU_IMAGE: usize = MAX_POU + 2 + MAX_BLOCKS * RECORD;
const R_TRIG: u32 = 1;
const F_TRIG: u32 = 2;
const CTU: u32 = 3;
const CTD: u32 = 4;
const TON: u32 = 5;
const TOF: u32 = 6;
const TP: u32 = 7;

pub(super) fn advance(
    kind: u32,
    preset: u32,
    high: bool,
    reset: bool,
    now: u64,
    state: &mut [u8],
) -> Result<bool, ()> {
    let was_high = state[0] & 1 != 0;
    let active = state[0] & 2 != 0;
    let mut value = u32::from_le_bytes(state[1..5].try_into().map_err(|_| ())?);
    let mut start = u64::from_le_bytes(state[5..13].try_into().map_err(|_| ())?);
    if state[0] > 3 || (!active && start != 0) || start > now || value > preset {
        return Err(());
    }
    let mut running = false;
    let q = match kind {
        R_TRIG | F_TRIG if !active && preset == 0 => high != was_high && high == (kind == R_TRIG),
        CTU | CTD if !active && preset <= 65535 => {
            if reset {
                value = if kind == CTU { 0 } else { preset };
            } else if high && !was_high {
                value = if kind == CTU {
                    (value + 1).min(preset)
                } else {
                    value.saturating_sub(1)
                };
            }
            value == if kind == CTU { preset } else { 0 }
        }
        TON | TOF | TP if preset <= 86_400_000 => {
            let begin = match kind {
                TON => high && !active,
                TOF => !high && was_high,
                _ => high && !was_high && !active && preset != 0,
            };
            if begin {
                start = now;
            }
            running = (active || begin)
                && match kind {
                    TON => high,
                    TOF => !high,
                    _ => true,
                };
            value = if running {
                ((now - start) / 1_000_000).min(u64::from(preset)) as u32
            } else {
                0
            };
            // TP: ein Anstieg im Ablaufscan startet keinen zweiten Impuls.
            if kind == TP && value == preset && !high {
                running = false;
                value = 0;
            }
            match kind {
                TON => high && value == preset,
                TOF => high || (running && value < preset),
                _ => running && value < preset,
            }
        }
        _ => return Err(()),
    };
    state[0] = u8::from(high) | (u8::from(running) << 1);
    state[1..5].copy_from_slice(&value.to_le_bytes());
    state[5..].copy_from_slice(&if running { start } else { 0 }.to_le_bytes());
    Ok(q)
}

fn run(
    plan: &[u32],
    inputs: &[u32],
    outputs: &mut [u32],
    image: &mut [u8],
    now: u64,
) -> Result<(), ()> {
    run_segments(plan, inputs, outputs, image, now, None)
}

fn run_with_frames(
    plan: &[u32],
    inputs: &[u32],
    outputs: &mut [u32],
    image: &mut [u8],
    now: u64,
) -> Result<(), ()> {
    let (&persistent, segments) = plan.split_first().ok_or(())?;
    run_segments(
        segments,
        inputs,
        outputs,
        image,
        now,
        Some(persistent as usize),
    )
}

fn run_segments(
    plan: &[u32],
    inputs: &[u32],
    outputs: &mut [u32],
    image: &mut [u8],
    now: u64,
    persistent: Option<usize>,
) -> Result<(), ()> {
    // Kopf: Anzahl FBs und BOOL-Zellen inkl. Q, ohne die beiden Pin-Hilfszellen.
    let [blocks, cells, body @ ..] = plan else {
        return Err(());
    };
    let mut rest = body;
    let (blocks, cells) = (*blocks as usize, *cells as usize);
    if !(1..=MAX_BLOCKS).contains(&blocks) {
        return Err(());
    }
    let limit = if persistent.is_some() {
        MAX_POU
    } else {
        MAX_LOCALS + blocks
    };
    let keep = persistent.unwrap_or(cells);
    if cells > limit
        || !(blocks..=cells).contains(&keep)
        || image.len() != cells + 2 + blocks * RECORD
    {
        return Err(());
    }
    let (bits, records) = image.split_at_mut(cells + 2);
    if bits.iter().any(|&v| v > 1) {
        return Err(());
    }
    // Frühere Funktionswerte dürfen nie Eingänge eines neuen Scans werden.
    bits[keep..cells].fill(0);
    for index in 0..blocks {
        let record = &mut records[index * RECORD..(index + 1) * RECORD];
        // Vor jedem Aufruf die bis dahin anstehenden BOOL-Zuweisungen und Pins
        // ausführen. Erst danach wird Q für nachfolgende Anweisungen sichtbar.
        let [length, target, kind, preset, body @ ..] = rest else {
            return Err(());
        };
        let (length, target) = (*length as usize, *target as usize);
        if length > body.len() || target >= keep {
            return Err(());
        }
        bits[cells..].fill(0);
        evaluate(&body[..length], inputs, outputs, bits)?;
        bits[target] = u8::from(advance(
            *kind,
            *preset,
            bits[cells] != 0,
            bits[cells + 1] != 0,
            now,
            record,
        )?);
        rest = &body[length..];
    }
    evaluate(rest, inputs, outputs, bits)?;
    if persistent.is_some() {
        bits[keep..].fill(0);
    }
    Ok(())
}

/// Fehler 1: ungültige Puffergrenzen, 2: ungültiger Plan oder Zustand.
/// Nur bei Erfolg (0) werden beide Bilder zurückgeschrieben.
///
/// # Safety
/// code und inputs müssen für len bzw. count ausgerichtete u32 lesbar sein.
/// outputs muss count ausgerichtete u32 exklusiv schreibbar umfassen.
/// memory muss für size Bytes exklusiv les- und schreibbar sein.
/// Alle Puffer müssen bis zur Rückkehr gültig und paarweise disjunkt bleiben.
#[no_mangle]
pub unsafe extern "C" fn sentinel_blocks_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    size: usize,
    now: u64,
) -> i32 {
    // SAFETY: identischer Puffervertrag; Auswertung bleibt auf Arbeitskopien.
    unsafe {
        timed::<MAX_IMAGE>(
            (code, len),
            inputs,
            outputs,
            count,
            (memory, size),
            now,
            run,
        )
    }
}

/// Eigene BOOL-Frames plus Standard-FBs. Zusätzliches erstes Planwort:
/// Anzahl langlebiger Zellen, einschließlich der Q-Zellen der Standard-FBs.
///
/// # Safety
/// Derselbe Puffervertrag wie bei `sentinel_blocks_scan_v1`.
#[no_mangle]
pub unsafe extern "C" fn sentinel_pou_blocks_scan_v1(
    code: *const u32,
    len: usize,
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    memory: *mut u8,
    size: usize,
    now: u64,
) -> i32 {
    // SAFETY: identischer Puffervertrag, eigene Obergrenze für den POU-Plan.
    unsafe {
        timed::<MAX_POU_IMAGE>(
            (code, len),
            inputs,
            outputs,
            count,
            (memory, size),
            now,
            run_with_frames,
        )
    }
}

type TimedPlan = fn(&[u32], &[u32], &mut [u32], &mut [u8], u64) -> Result<(), ()>;

// Puffervertrag wie sentinel_blocks_scan_v1. Der jeweilige Plan prüft sein
// eigenes Zustandsformat vor der gemeinsamen Übernahme beider Bilder.
pub(super) unsafe fn timed<const LIMIT: usize>(
    (code, len): (*const u32, usize),
    inputs: *const u32,
    outputs: *mut u32,
    count: usize,
    (memory, size): (*mut u8, usize),
    now: u64,
    run: TimedPlan,
) -> i32 {
    if code.is_null()
        || inputs.is_null()
        || outputs.is_null()
        || memory.is_null()
        || len > MAX_PROGRAM
        || !(1..=MAX_STATIONS).contains(&count)
        || size > LIMIT
    {
        return 1;
    }
    let mut pending = [0; LIMIT];
    let mut next = [0; MAX_STATIONS];
    // SAFETY: Aufrufvertrag und oben geprüfte Längen; lokale Arbeitskopien.
    let plan = unsafe { std::slice::from_raw_parts(code, len) };
    let words = unsafe { std::slice::from_raw_parts(inputs, count) };
    unsafe { std::ptr::copy_nonoverlapping(memory, pending.as_mut_ptr(), size) };
    if run(plan, words, &mut next[..count], &mut pending[..size], now).is_err() {
        return 2;
    }
    // SAFETY: unveränderte Zielpuffer laut Vertrag; keine Überlappung.
    unsafe {
        std::ptr::copy_nonoverlapping(pending.as_ptr(), memory, size);
        std::ptr::copy_nonoverlapping(next.as_ptr(), outputs, count);
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    // Eine TON-Instanz, IN := I0, PT := T#1ms, Q0 := Timer.Q
    const TIMER: [u32; 10] = [1, 1, 2, 0, TON, 1, 0x20000, 0x90001, 0x80000, 0x70000];

    fn scan(code: &[u32], image: &mut [u8], now: u64) -> (i32, u32) {
        let input = 1;
        let mut output = 99;
        // SAFETY: disjunkte lokale Daten und exakte Längen.
        let rc = unsafe {
            sentinel_blocks_scan_v1(
                code.as_ptr(),
                code.len(),
                &input,
                &mut output,
                1,
                image.as_mut_ptr(),
                image.len(),
                now,
            )
        };
        (rc, output)
    }

    #[test]
    fn frames_keep_state_but_clear_scratch_and_pins() {
        // 1 dauerhafte Q-Zelle, 1 temporäre Zelle, 2 Pins und 1 TON.
        // Vor dem ersten Schreiben die temporäre Zelle lesen: immer FALSE.
        let code = [
            1, 1, 2, 4, 0, TON, 1, 0x80001, 0x70001, 0x20000, 0x90002, 0x80000, 0x70000, 0x10000,
            0x90001,
        ];
        let mut image = [0; 17];
        image[1] = 1;
        let mut out = [0];
        for (now, value) in [(0, 0), (999_999, 0), (1_000_000, 1)] {
            run_with_frames(&code, &[1], &mut out, &mut image, now).unwrap();
            assert_eq!(out, [value]);
            assert_eq!(&image[1..4], &[0; 3]);
        }
    }

    #[test]
    fn frame_limits_and_late_error_do_not_publish() {
        let mut code = vec![1];
        code.extend(TIMER);
        code[2] = MAX_POU as u32;
        code[8] = 0x90000 | code[2];
        let mut image = [0; MAX_POU + 2 + RECORD];
        let mut out = 42;
        let input = 1;
        let call = |plan: &[u32], data: &mut [u8], result: &mut u32| {
            // SAFETY: disjunkte lokale Puffer mit passenden Längen.
            unsafe {
                sentinel_pou_blocks_scan_v1(
                    plan.as_ptr(),
                    plan.len(),
                    &input,
                    result,
                    1,
                    data.as_mut_ptr(),
                    data.len(),
                    10,
                )
            }
        };
        assert_eq!(call(&code, &mut image, &mut out), 0);
        assert_eq!(out, 0);
        assert_eq!(image[MAX_POU + 2], 3);
        let saved = image;
        out = 42;
        for (index, bad) in [(0, 0), (0, 1025), (2, 1025), (4, 1)] {
            let mut invalid = code.clone();
            invalid[index] = bad;
            assert_eq!(call(&invalid, &mut image, &mut out), 2);
        }
        code.push(0x80000);
        assert_eq!(call(&code, &mut image, &mut out), 2);
        assert_eq!(call(&[], &mut image, &mut out), 2);
        assert_eq!(call(&code, &mut [0; MAX_POU_IMAGE + 1], &mut out), 1);
        assert_eq!(image, saved);
        assert_eq!(out, 42);
    }

    #[test]
    fn elapsed_from_start_until_last_u64_nanosecond() {
        let mut image = [0; 16];
        let first = u64::MAX - 1_000_000;
        assert_eq!(scan(&TIMER, &mut image, first), (0, 0));
        let unchanged = image;
        assert_eq!(scan(&TIMER, &mut image, first - 1), (2, 99));
        assert_eq!(image, unchanged);
        assert_eq!(scan(&TIMER, &mut image, u64::MAX - 1), (0, 0));
        assert_eq!(scan(&TIMER, &mut image, u64::MAX), (0, 1));
        assert_eq!(image[4..8], 1u32.to_le_bytes());
    }

    #[test]
    fn late_error_does_not_commit_timer_or_output() {
        let mut image = [0; 16];
        let mut invalid = TIMER.to_vec();
        invalid[5] = 0;
        invalid.push(0x80003);
        assert_eq!(scan(&invalid, &mut image, 42), (2, 99));
        assert_eq!(image, [0; 16]);
    }

    #[test]
    fn malformed_segments_and_state_are_rejected() {
        for (index, bad) in [
            (0, 65),
            (1, 0),
            (2, u32::MAX),
            (3, 1),
            (4, 8),
            (5, 86_400_001),
        ] {
            let mut code = TIMER;
            code[index] = bad;
            assert_eq!(scan(&code, &mut [0; 16], 0), (2, 99));
        }
        for end in 0..8 {
            assert_eq!(scan(&TIMER[..end], &mut [0; 16], 0), (2, 99));
        }
        for bad in [0, 3, 4, 8] {
            let mut image = [0; 16];
            image[bad] = 7;
            let before = image;
            assert_eq!(scan(&TIMER, &mut image, 10), (2, 99));
            assert_eq!(image, before);
        }
        assert_eq!(scan(&TIMER, &mut [0; 15], 0), (2, 99));
        assert_eq!(scan(&TIMER, &mut [0; MAX_IMAGE + 1], 0), (1, 99));
    }
}
