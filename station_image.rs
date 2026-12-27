//! Lokales Simulatorabbild für die Codecs, ohne Transport oder Laufzeitbezug.

const ROW: usize = 6; // Adresse, IW und Soll-QW als drei native u16.
pub const MAX_IMAGE: usize = 125 * ROW;

pub fn decode(image: &[u8]) -> Option<[Option<&[u8; ROW]>; 126]> {
    let (rows, tail) = image.as_chunks::<ROW>();
    if image.len() > MAX_IMAGE || !tail.is_empty() {
        return None;
    }
    let mut stations = [None; 126];
    for row in rows {
        let address = u16::from_ne_bytes([row[0], row[1]]) as usize;
        if address >= stations.len() || address == 2 || stations[address].is_some() {
            return None;
        }
        stations[address] = Some(row);
    }
    Some(stations)
}
