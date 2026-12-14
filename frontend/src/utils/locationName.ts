export function normalizeLocationName(location: string): string {
  return location.trim().replace(/\s+/g, ' ').toLowerCase().normalize('NFC')
}
