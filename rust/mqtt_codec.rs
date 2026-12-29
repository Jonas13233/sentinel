//! Festes MQTT-3.1.1-PUBLISH für das freigegebene Simulatorabbild.
//! QoS 0, DUP und RETAIN aus. Kein allgemeiner Topic- oder Nachrichtenkanal.

use crate::station_image::{decode, MAX_IMAGE};
use std::io::Write;

const TOPIC: &[u8] = b"sentinel/simulator/v1/words";
// 3 Headerbytes, 29 Topicbytes, 27 JSON-Rahmenbytes und je höchstens
// 46 Zeichen plus Komma pro Station. Remaining Length benötigt höchstens zwei Bytes.
const CAPACITY: usize = 6000;

fn packet(image: &[u8], out: &mut [u8]) -> Option<usize> {
    let stations = decode(image)?;
    let capacity = out.len();
    let mut body = out.get_mut(3..)?;
    body.write_all(&(TOPIC.len() as u16).to_be_bytes()).ok()?;
    body.write_all(TOPIC).ok()?;
    body.write_all(br#"{"version":1,"stations":["#).ok()?;
    let mut separator = "";
    for (address, entry) in stations.iter().enumerate() {
        let Some(row) = entry else { continue };
        let inputs = u16::from_ne_bytes([row[2], row[3]]);
        let outputs = u16::from_ne_bytes([row[4], row[5]]);
        write!(
            body,
            r#"{separator}{{"address":{address},"inputs":{inputs},"outputs":{outputs}}}"#
        )
        .ok()?;
        separator = ",";
    }
    body.write_all(b"]}").ok()?;
    let end = capacity - body.len();
    let remaining = end - 3;
    out[0] = 0x30;
    if remaining < 128 {
        out[1] = remaining as u8;
        out.copy_within(3..end, 2);
        Some(end - 1)
    } else {
        out[1] = (remaining as u8 & 0x7f) | 0x80;
        out[2] = (remaining >> 7) as u8;
        Some(end)
    }
}

/// Bytezahl des Pakets, -1 bei ungültiger Übergabe, -2 bei ungültigem Abbild.
/// Die Stationsfreigabe muss vor dem Aufruf geprüft sein.
///
/// # Safety
/// Das Abbild muss für die angegebene Länge lesbar, der Ausgabepuffer
/// exklusiv beschreibbar sein. Nur positive Rückgabelängen verwenden.
#[no_mangle]
pub unsafe extern "C" fn sentinel_mqtt_publish_v1(
    image: *const u8,
    bytes: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if image.is_null() || bytes > MAX_IMAGE || output.is_null() || capacity != CAPACITY {
        return -1;
    }
    let image = unsafe { std::slice::from_raw_parts(image, bytes) };
    let out = unsafe { std::slice::from_raw_parts_mut(output, capacity) };
    packet(image, out).map_or(-2, |n| n as i32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_and_full() {
        let mut out = [0; CAPACITY];
        assert_eq!(packet(&[], &mut out), Some(58));
        assert_eq!(&out[..4], &[0x30, 56, 0, 27]);
        assert_eq!(&out[31..58], br#"{"version":1,"stations":[]}"#);
        let mut image = Vec::new();
        for address in (0_u16..=125).rev().filter(|a| *a != 2) {
            image.extend(address.to_ne_bytes());
            image.extend([255; 4]);
        }
        let n = packet(&image, &mut out).unwrap();
        assert_eq!(n, 5825);
        assert_eq!(out[1] & 0x80, 0x80);
        assert_eq!(usize::from(out[1] & 127) + 128 * usize::from(out[2]), n - 3);
        assert!(out[..n].ends_with(br#"{"address":125,"inputs":65535,"outputs":65535}]}"#));
        assert_eq!(packet(&image, &mut out[..n - 1]), None);
    }

    #[test]
    fn invalid_image_and_abi() {
        let mut out = [42; CAPACITY];
        let request = [0; MAX_IMAGE + 1];
        let src = request.as_ptr();
        let dst = out.as_mut_ptr();
        let call = |src, n, dst, size| unsafe { sentinel_mqtt_publish_v1(src, n, dst, size) };
        assert_eq!(call(std::ptr::null(), 0, dst, CAPACITY), -1);
        assert_eq!(call(src, 0, std::ptr::null_mut(), CAPACITY), -1);
        assert_eq!(call(src, request.len(), dst, CAPACITY), -1);
        assert_eq!(call(src, 0, dst, CAPACITY - 1), -1);
        assert_eq!(call(src, 1, dst, CAPACITY), -2);
        assert_eq!(call(src, 12, dst, CAPACITY), -2);
        assert_eq!(out, [42; CAPACITY]);
    }
}
