/** Map a wall clock in an IANA zone to an ISO timestamp with its actual offset. */
export function scheduledInstant(value: string, timeZone: string, occurrence: 'first' | 'second' = 'first') {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) throw new Error('Choose a date and time.');
  const utc = Date.parse(value + ':00Z');
  if (!Number.isFinite(utc)) throw new Error('Choose a valid date and time.');
  const format = new Intl.DateTimeFormat('sv-SE', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  });
  const wallAt = (instant: number) => format.format(new Date(instant)).replace(' ', 'T');
  const samples = [-24, 0, 24].map(hours => utc + hours * 3600000);
  const offsets = new Set(samples.map(instant => Date.parse(wallAt(instant) + ':00Z') - instant));
  const matches = [...offsets].filter(offset => wallAt(utc - offset) === value).sort((a, b) => b - a);
  if (!matches.length) throw new Error('This local time does not exist in the selected timezone.');
  const offset = matches[occurrence === 'second' && matches.length > 1 ? 1 : 0];
  const minutes = Math.abs(offset) / 60000;
  const pad = (number: number) => String(number).padStart(2, '0');
  return `${value}:00${offset < 0 ? '-' : '+'}${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
}

export function tomorrowAt(hour: number, timeZone: string) {
  const day = new Intl.DateTimeFormat('sv-SE', {timeZone, year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date());
  const tomorrow = new Date(Date.parse(day + 'T00:00:00Z') + 86400000).toISOString().slice(0, 10);
  return `${tomorrow}T${String(hour).padStart(2, '0')}:00`;
}
