//! Bitzuordnung für den Speichertakt. Keine Zustände oder Gerätetreiber.

use crate::MAX_STATIONS;

const MIXED: usize = 32;
const MAX_LINKS: usize = 256;

// Kopf: Richtung (0: IW zum ST, 1: QW vom ST), Anzahl ST-Stationen,
// Anzahl Mischstationen, deren Eingangsbreiten in Bytes. Nur Breite 2
// hat Ausgänge. Jeder Link: Quellindex, Quellbit, Zielindex, Zielbit.
// Indizes beziehen sich auch für Q auf die vollständige Stationsliste.
fn project(plan: &[u8], data: &[u8], result: &mut [u32]) -> Option<usize> {
    let &[direction, logical, mixed, ref body @ ..] = plan else {
        return None;
    };
    let (n, m) = (usize::from(logical), usize::from(mixed));
    if direction > 1
        || !(1..=MAX_STATIONS).contains(&n)
        || !(1..=MIXED).contains(&m)
        || body.len() < m
    {
        return None;
    }
    let output = direction == 1;
    let (widths, links) = body.split_at(m);
    let writable = widths.iter().filter(|&&w| w == 2).count();
    let count = if output { writable } else { n };
    if writable == 0
        || !widths.iter().all(|w| matches!(w, 2 | 4))
        || result.len() != count
        || links.len() > MAX_LINKS * 4
        || links.len() & 3 != 0
        || output && links.is_empty()
    {
        return None;
    }

    let (sources, targets) = if output { (n, m) } else { (m, n) };
    let mut words = [0u32; MAX_STATIONS];
    let mut used = [0u32; MAX_STATIONS];
    let mut assigned = [0u32; MAX_STATIONS];
    let mut projected = [0u32; MAX_STATIONS];
    let mut bytes = data;
    for (i, word) in words[..sources].iter_mut().enumerate() {
        let size = if output { 2 } else { usize::from(widths[i]) };
        let mut raw = [0; 4];
        raw[..size].copy_from_slice(bytes.get(..size)?);
        bytes = &bytes[size..];
        *word = u32::from_le_bytes(raw);
    }
    if !bytes.is_empty() {
        return None;
    }
    for link in links.chunks(4) {
        let (s, t) = (usize::from(link[0]), usize::from(link[2]));
        if s >= sources || t >= targets || output && widths[t] != 2 {
            return None;
        }
        let bits = if output { 16 } else { widths[s] * 8 };
        if link[1] >= bits || link[3] >= 16 {
            return None;
        }
        let from = 1u32 << link[1];
        let to = 1u32 << link[3];
        if used[s] & from != 0 || assigned[t] & to != 0 {
            return None;
        }
        used[s] |= from;
        assigned[t] |= to;
        if words[s] & from != 0 {
            projected[t] |= to;
        }
    }
    // Erst nach vollständiger Prüfung veröffentlichen. Keine aktiven
    // unzugeordneten Programm-Ausgänge verschlucken.
    if output {
        if (0..n).any(|i| words[i] & !used[i] != 0) {
            return None;
        }
        let outputs = (0..m).filter(|&i| widths[i] == 2);
        for (word, i) in result.iter_mut().zip(outputs) {
            *word = projected[i];
        }
    } else {
        result.copy_from_slice(&projected[..n]);
    }
    Some(count)
}

/// Anzahl geschriebener u32 (nur 16 Nutzbits), bei Fehler 0 ohne Änderung.
/// Daten: Eingangsnutzbytes bzw. alle logischen Q-Wörter, Little Endian.
///
/// # Safety
/// plan und data müssen für die jeweilige Länge lesbar sein, result für
/// capacity ausgerichtete u32 exklusiv beschreibbar. Bis zur Rückkehr gültig.
#[no_mangle]
pub unsafe extern "C" fn sentinel_mapped_io_v1(
    plan: *const u8,
    len: usize,
    data: *const u8,
    bytes: usize,
    result: *mut u32,
    capacity: usize,
) -> usize {
    if plan.is_null()
        || data.is_null()
        || result.is_null()
        || !(4..=3 + MIXED + 4 * MAX_LINKS).contains(&len)
        || !(2..=2 * MAX_STATIONS).contains(&bytes)
        || !(1..=MAX_STATIONS).contains(&capacity)
    {
        return 0;
    }
    let plan = unsafe { std::slice::from_raw_parts(plan, len) };
    let data = unsafe { std::slice::from_raw_parts(data, bytes) };
    let result = unsafe { std::slice::from_raw_parts_mut(result, capacity) };
    project(plan, data, result).unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn call(plan: &[u8], data: &[u8], out: &mut [u32]) -> usize {
        unsafe {
            sentinel_mapped_io_v1(
                plan.as_ptr(),
                plan.len(),
                data.as_ptr(),
                data.len(),
                out.as_mut_ptr(),
                out.len(),
            )
        }
    }

    #[test]
    fn both_directions_and_empty_inputs() {
        let mut out = [55; 2];
        let input = [0, 2, 3, 2, 4, 2, 1, 31, 0, 15, 2, 15, 1, 1];
        assert_eq!(call(&input, &[0, 0, 0, 0, 0, 128, 0, 128], &mut out), 2);
        assert_eq!(out, [32768, 2]);
        assert_eq!(call(&input[..6], &[255; 8], &mut out), 2);
        assert_eq!(out, [0, 0]);
        let output = [1, 2, 3, 2, 4, 2, 0, 15, 2, 0, 1, 1, 0, 15];
        assert_eq!(call(&output, &[0, 128, 2, 0], &mut out), 2);
        assert_eq!(out, [32768, 1]);
        assert_eq!(call(&output, &[1, 128, 2, 0], &mut out), 0);
        assert_eq!(out, [32768, 1]);
    }

    #[test]
    fn bad_plans_and_buffers_never_publish() {
        let mut out = [17; 2];
        let plan = [1, 2, 3, 2, 4, 2, 0, 15, 2, 0, 1, 15, 0, 0];
        let data = [0; 4];
        for (i, bad) in [
            (0, 2),
            (1, 0),
            (1, 126),
            (2, 33),
            (3, 3),
            (6, 2),
            (7, 16),
            (8, 1),
            (8, 3),
            (9, 16),
            (10, 0),
            (12, 2),
        ] {
            let mut p = plan;
            p[i] = bad;
            assert_eq!(call(&p, &data, &mut out), 0);
        }
        for n in [0, 3, 5, 6, 9, 13] {
            assert_eq!(call(&plan[..n], &data, &mut out), 0);
        }
        for n in [0, 1, 3, 5, 251] {
            assert_eq!(call(&plan, &[0; 251][..n], &mut out), 0);
        }
        assert_eq!(call(&plan, &data, &mut out[..1]), 0);
        assert_eq!(call(&[0, 2, 2, 2, 4, 0, 16, 0, 0], &[0; 6], &mut out), 0);
        assert_eq!(call(&[0, 2, 2, 2, 4, 1, 32, 0, 0], &[0; 6], &mut out), 0);
        assert_eq!(out, [17; 2]);
    }

    #[test]
    fn full_plan_boundaries() {
        let mut plan = vec![0, 125, 32];
        plan.extend([2; 32]);
        for i in 0..=255u8 {
            plan.extend([31 - i / 16, i % 16, 124 - i / 16, 15 - i % 16]);
        }
        let mut out = [0; MAX_STATIONS];
        assert_eq!(call(&plan, &[255; 64], &mut out), 125);
        assert_eq!(out[109..], [65535; 16]);
        assert_eq!(out[..109], [0; 109]);
        plan.extend([0, 0, 0, 0]);
        assert_eq!(call(&plan, &[0; 64], &mut out), 0);
        assert_eq!(out[124], 65535);
    }
}
