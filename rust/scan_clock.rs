//! Absolute Zeitfenster des Speicherlaufs; keine eigene Uhr und kein Warten.

const MS: u64 = 1_000_000;
const LIMIT: u64 = 60_000 * MS;

/// Exklusives Intervallende in ns ab erstem Start, bei Fehler 0.
/// Relative Differenzen halten auch nahe u64::MAX ohne Zeitumbruch.
#[no_mangle]
pub extern "C" fn sentinel_scan_window_v1(
    ready: u64,
    first: u64,
    period: u64,
    count: u64,
    number: u64,
    start: u64,
    finish: u64,
) -> u64 {
    if !(10 * MS..=1000 * MS).contains(&period)
        || period.checked_rem(MS) != Some(0)
        || !(2..=256).contains(&count)
        || !(1..=count).contains(&number)
        || (count - 1) * period >= LIMIT
        || ready > first
        || first > start
        || start > finish
        || finish - ready >= LIMIT
        || (number == 1 && start != first)
    {
        return 0;
    }
    // Beide Zeitpunkte müssen demselben, tatsächlich erwarteten Takt
    // angehören. Verspätungen verschieben das Raster nicht.
    let slot = (start - first) / period;
    if slot != number - 1 || (finish - first) / period != slot {
        return 0;
    }
    number * period
}

#[cfg(test)]
mod tests {
    use super::{sentinel_scan_window_v1 as end, LIMIT, MS};

    #[test]
    fn exact_edges_and_drift() {
        let p = 40 * MS;
        let f = 123;
        for n in 1..=256 {
            let lo = f + (n - 1) * p;
            let hi = lo + p;
            assert_eq!(end(1, f, p, 256, n, lo, hi - 1), n * p);
            assert_eq!(end(1, f, p, 256, n, lo, hi), 0);
            assert_eq!(end(1, f, p, 256, n, lo - 1, lo), 0);
            assert_eq!(end(1, f, p, 256, n, hi, hi), 0);
            let late = if n == 1 { 0 } else { n * p };
            assert_eq!(end(1, f, p, 256, n, hi - 1, hi - 1), late);
        }
    }

    #[test]
    fn bounded_schedule_and_session() {
        let p = 1000 * MS;
        for bad in [0, 9 * MS, 10 * MS + 1, p + MS, u64::MAX] {
            assert_eq!(end(0, 0, bad, 2, 1, 0, 0), 0);
        }
        for bad in [0, 1, 61, 257, u64::MAX] {
            assert_eq!(end(0, 0, p, bad, 1, 0, 0), 0);
        }
        for bad in [0, 3, u64::MAX] {
            assert_eq!(end(0, 0, p, 2, bad, 0, 0), 0);
        }
        assert_eq!(end(0, 1, p, 60, 60, LIMIT - 1, LIMIT - 1), LIMIT);
        assert_eq!(end(0, 1, p, 60, 60, LIMIT - 1, LIMIT), 0);
    }

    #[test]
    fn ordered_without_wrapping() {
        let p = 10 * MS;
        let max = u64::MAX;
        assert_eq!(end(max - p, max - p, p, 2, 2, max, max), 2 * p);
        assert_eq!(end(max, max, p, 2, 1, max, 0), 0);
        assert_eq!(end(max, 0, p, 2, 1, 0, 0), 0);
        assert_eq!(end(0, max, p, 2, 2, p, p), 0);
        assert_eq!(end(0, 0, p, 2, 2, p, p - 1), 0);
        assert_eq!(end(0, 0, p, 2, 2, max, max), 0);
    }
}
