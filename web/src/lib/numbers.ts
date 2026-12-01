/** Parses a positive whole number from a numeric form field, optionally capped. */
export function parsePositiveInt(value: number | "", max?: number): number | null {
  if (value === "" || !Number.isInteger(value) || value < 1) return null;
  if (max !== undefined && value > max) return null;
  return value;
}
