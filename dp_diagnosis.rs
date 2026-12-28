//! Unabhängige Prüfung der sechs Standardbytes. Kein FDL-Parser oder Buszugriff.

/// Niedrige 48 Bits: sechs DU-Bytes in Netzreihenfolge.
/// Ergebnis: Identnummer ab Bit 8, Klasse im unteren Byte; 0 bei Ablehnung.
/// Die Klasse allein bestätigt weder den Solltyp noch die Betriebsbereitschaft.
#[no_mangle]
pub extern "C" fn sentinel_dp_diagnosis_v1(data: u64, master: u32) -> u32 {
    let [a, b, status, flags, extra, owner, high, low] = data.to_be_bytes();
    let ident = u16::from_be_bytes([high, low]);
    if a != 0
        || b != 0
        || master > 125
        || (owner != 255 && u32::from(owner) != master)
        || status & 0x80 != 0
        || flags & 4 == 0
        || matches!(ident, 0 | 65535)
    {
        return 0;
    }
    let class = match (owner, status, flags, extra) {
        (255, 0 | 2, 4 | 5, 0) => 2, // ungebundenes Ausgangsmuster
        (0..=125, 0, 12, 0) => 3,    // eigene Masteradresse und Watchdog-Muster
        _ => 1,
    };
    (u32::from(ident) << 8) | class
}

/// Anzahl der Einzelmeldungen im SENTINEL-Aufzeichnungsprofil, -1 bei Fehler.
/// Nur Blockgrenzen und Budget, keine Hersteller- oder Kanalzuordnung.
fn faults(du: &[u8]) -> Option<i32> {
    let mut rest = du.get(6..)?;
    let mut count = 0;
    while let Some(&head) = rest.first() {
        let size = usize::from(head & 63);
        match head >> 6 {
            0 if size >= 1 => rest = rest.get(size..)?,
            1 if size >= 2 => {
                for byte in rest.get(1..size)? {
                    count += byte.count_ones() as i32;
                }
                rest = &rest[size..];
            }
            2 => {
                rest = rest.get(3..)?;
                count += 1;
            }
            _ => return None,
        }
    }
    Some(count)
}

/// Prüft den erweiterten Teil einer bereits geprüften Standarddiagnose.
///
/// # Safety
/// Bei 6..=244 Bytes muss der Zeiger auf entsprechend viele während
/// des Aufrufs lesbare und unveränderte Bytes zeigen.
#[no_mangle]
pub unsafe extern "C" fn sentinel_dp_fault_count_v1(du: *const u8, len: usize) -> i32 {
    if du.is_null() || !(6..=244).contains(&len) {
        return -1;
    }
    faults(unsafe { std::slice::from_raw_parts(du, len) }).unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::sentinel_dp_diagnosis_v1 as check;

    #[test]
    fn diagnostic_blocks_and_truncation() {
        let count_faults =
            |du: &[u8]| unsafe { super::sentinel_dp_fault_count_v1(du.as_ptr(), du.len()) };
        assert_eq!(
            unsafe { super::sentinel_dp_fault_count_v1(std::ptr::null(), 6) },
            -1
        );
        assert_eq!(count_faults(&[0; 5]), -1);
        assert_eq!(count_faults(&[0; 6]), 0);
        assert_eq!(count_faults(&[1; 244]), 0);
        assert_eq!(count_faults(&[1; 245]), -1);
        for head in 0..=255_u8 {
            let mut du = vec![0; 6];
            du.push(head);
            let len = match head {
                1..=63 => head,
                66..=127 => head - 64,
                128..=191 => 3,
                _ => {
                    assert_eq!(count_faults(&du), -1);
                    continue;
                }
            };
            while du.len() < 6 + usize::from(len) {
                assert_eq!(count_faults(&du), -1);
                du.push(255);
            }
            let count = match head >> 6 {
                0 => 0,
                1 => i32::from(len - 1) * 8,
                _ => 1,
            };
            assert_eq!(count_faults(&du), count);
            du.extend([0x42, 0x81, 0xbf, 0, 0]);
            assert_eq!(count_faults(&du), count + 3);
            du.push(0xc0);
            assert_eq!(count_faults(&du), -1);
        }
    }

    #[test]
    fn exact_status_combinations_and_ident_byte_order() {
        for first in 0..=255_u64 {
            for second in 0..=255_u64 {
                let raw = first << 40 | second << 32 | 0x1234;
                let free = check(raw | 0xff0000, 0);
                let bound = check(raw, 0);
                if first >= 128 || second & 4 == 0 {
                    assert_eq!((free, bound), (0, 0));
                } else {
                    assert_eq!(
                        free,
                        0x123401
                            + u32::from((first == 0 || first == 2) && (second == 4 || second == 5))
                    );
                    assert_eq!(bound, 0x123401 + 2 * u32::from(first == 0 && second == 12));
                }
            }
        }
        assert_eq!(check(0x000c_007d_fffe, 125), 0xfffe03);
        assert_eq!(check(0x000c_807d_0001, 125), 0x101);
        assert_eq!(check(0x000c_00ff_0017, 0), 0x1701);
    }

    #[test]
    fn bad_master_width_binding_and_reserved_ids() {
        for raw in [
            0x0004_00ff_0000,
            0x0004_00ff_ffff,
            0x0004_0002_0017,
            0x0001_0004_00ff_0017,
            0x8000_0004_00ff_0017,
        ] {
            assert_eq!(check(raw, 0), 0);
        }
        assert_eq!(check(0x0004_00ff_0017, 126), 0);
        assert_eq!(check(0x0004_00ff_0017, u32::MAX), 0);
    }
}
