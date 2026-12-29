//! Ein SFC-Schritt mit maximal zwei komplementären Transitionen.
//! Keine Zeiger oder E/A. Die Projektprüfung löst vorab alle Aliase auf.

fn station(address: u32) -> bool {
    address <= 125 && address != 2
}

/// Aktion: Adresse ab Bit 8 und Ausgangsbit + 1 im unteren Byte, 0 = keine.
/// Kante: Adresse ab Bit 24, Negation in Bit 20, Eingangsbit in 16..19,
/// Ziel-ID in 0..15. Fehlende Kanten stehen hinten und sind 0.
/// Ergebnis: Q-Adresse, Q-Maske und Folge-ID (je 16 Bit); 0 bei Fehler.
#[no_mangle]
pub extern "C" fn sentinel_sfc_step_v1(
    active: u32,
    action: u32,
    first: u32,
    second: u32,
    word: u32,
) -> u64 {
    if !(1..=65535).contains(&active) || word > 65535 {
        return 0;
    }
    let output = if action == 0 {
        0
    } else {
        let bit = action & 255;
        let address = action >> 8;
        if !station(address) || !(1..=16).contains(&bit) {
            return 0;
        }
        (u64::from(address) << 32) | (1 << (15 + bit))
    };
    if second != 0
        && (first == 0 || (first ^ second) >> 16 != 0x10 || first as u16 == second as u16)
    {
        return 0;
    }
    let mut next = active;
    for edge in [first, second] {
        if edge == 0 {
            continue;
        }
        let target = edge & 65535;
        if target == 0 || target == active || !station(edge >> 24) || edge & 0x00e0_0000 != 0 {
            return 0;
        }
        let high = word & (1 << ((edge >> 16) & 15)) != 0;
        if high != (edge & (1 << 20) != 0) {
            next = target;
        }
    }
    output | u64::from(next)
}

#[cfg(test)]
mod tests {
    use super::sentinel_sfc_step_v1 as step;

    #[test]
    fn both_orders_and_all_words_select_one_target() {
        let edge = (125 << 24) | (15 << 16);
        let direct = edge | 65535;
        let inverse = edge | (1 << 20) | 2;
        let action = (125 << 8) | 16;
        let output = (125_u64 << 32) | (32768 << 16);
        for word in 0..=65535 {
            let expected = output | if word >= 32768 { 65535 } else { 2 };
            assert_eq!(step(1, action, direct, inverse, word), expected);
            assert_eq!(step(1, action, inverse, direct, word), expected);
        }
        // S0.I0 und S0.Q0 sind keine fehlenden Operanden.
        assert_eq!(step(65535, 1, 1, 0, 0), 0x1ffff);
        assert_eq!(step(65535, 1, 1, 0, 1), 0x10001);
        assert_eq!(step(65535, 0, 0, 0, 1), 65535);
        assert_eq!(step(1, 0, inverse, 0, 32768), 1);
        assert_eq!(step(1, 0, inverse, 0, 0), 2);
    }

    #[test]
    fn reject_invalid_action_or_even_an_unselected_bad_edge() {
        let inverse = (1 << 20) | 3;
        for action in [17, 256, 513, (126 << 8) | 1, u32::MAX] {
            assert_eq!(step(1, action, 2, inverse, 1), 0);
        }
        for edge in [
            1,
            1 << 16,
            (2 << 24) | 3,
            (126 << 24) | 3,
            (1 << 21) | 3,
            u32::MAX,
        ] {
            assert_eq!(step(1, 1, edge, 0, 0), 0);
        }
        for other in [
            3,
            inverse - 1,
            inverse - 2,
            inverse | (1 << 16),
            inverse | (1 << 24),
        ] {
            assert_eq!(step(1, 1, 2, other, 1), 0);
        }
        assert_eq!(step(1, 1, 0, inverse, 1), 0);
        assert_eq!(step(1, 1, 2, inverse, 65536), 0);
        assert_eq!(step(0, 1, 2, inverse, 1), 0);
        assert_eq!(step(65536, 1, 2, inverse, 1), 0);
    }
}
