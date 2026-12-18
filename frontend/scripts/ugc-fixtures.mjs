// Original animated test illustrations. No generated or third-party footage.
import sharp from 'sharp';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdirSync } from 'node:fs';
const dest = process.argv[2] || 'public/formats';
mkdirSync(dest, { recursive: true });
const box = (x, y, w, h, c, r = 20) =>
  `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${c}"/>`;
const circle = (x, y, r, c) => `<circle cx="${x}" cy="${y}" r="${r}" fill="${c}"/>`;
const label = (x, y, t, c = '#fff', s = 22) =>
  `<text x="${x}" y="${y}" fill="${c}" font-family="Arial" font-weight="bold" font-size="${s}">${t}</text>`;
const ink = '#201c39',
  cream = '#fff4dc';
function scene(kind, t) {
  const alt = kind === 'reaction' || kind === 'alternate',
    skin = alt ? '#ac634b' : '#efa372',
    hair = alt ? '#1c2032' : '#44203a';
  const y = 328 + 7 * Math.sin(t * 4),
    look = Math.min(1, t * 1.8),
    phone = 455 - 38 * look + 6 * Math.cos(t * 4);
  let art =
    box(0, 0, 360, 640, alt ? '#a7dfcc' : '#fac894', 0) +
    box(13, 32, 179, 320, '#fff3de') +
    box(24, 44, 156, 289, '#9cd5da') +
    circle(80, 135, 33, '#fff4ce') +
    box(215, 80, 120, 155, cream) +
    circle(275, 157, 45, '#e77365') +
    box(0, 430, 360, 230, '#a87576', 0);
  art +=
    circle(183, y, 123, hair) +
    box(61, y, 245, 240, hair, 52) +
    box(35, 441, 295, 250, alt ? '#ee704e' : '#6356ce', 99) +
    box(149, 385, 64, 89, skin, 28) +
    box(95, y - 83, 172, 190, skin, 82) +
    circle(125, y - 86, 43, hair) +
    circle(209, y - 94, 55, hair);
  for (const x of [150, 220]) {
    art +=
      circle(x, y, 12 + 6 * look, cream) +
      circle(x + 3, y + 5, 8, ink) +
      box(x - 15, y - 25 - 12 * look, 32, 6, hair, 4);
  }
  art +=
    circle(188, y + 55, 5 + 12 * look, ink) +
    box(202, phone, 85, 155, ink, 18) +
    circle(221, phone + 20, 10, '#9f97bb') +
    box(256, phone + 61, 42, 96, skin, 20);
  const fitness = kind === 'fitness';
  if (kind === 'demo' || fitness || (kind === 'silent' && t >= 3)) {
    const p = t % 3,
      active = p > 1;
    art =
      box(0, 0, 360, 640, ink, 0) +
      label(34, 124, fitness ? 'Training' : 'Focus', cream, 34) +
      label(34, 165, fitness ? 'Workout timer' : 'App blocking', '#aba1f7') +
      circle(180, 305, 104, '#393457') +
      circle(180, 305, 92, active ? '#a2f4ca' : '#ddd7ff') +
      label(121, 316, active ? '24:59' : '25:00', ink, 40) +
      box(34, 455, 292, 65, active ? '#a2f4ca' : '#9582ff') +
      label(82, 495, active ? (fitness ? 'Timer running' : 'Apps blocked') : 'Start session', ink, 24) +
      circle(210, 550 - Math.min(1, p) * 66, 12, '#fff');
  }
  if (kind === 'keyed')
    art =
      box(0, 0, 360, 640, ink, 0) +
      label(32, 120, 'Session complete', cream, 32) +
      circle(180, 284, 116, '#a2f4ca') +
      label(103, 300, '25:00', ink, 58) +
      '<g transform="translate(145,230) scale(.62)">' +
      art.slice(art.indexOf('<circle cx="183"')) +
      '</g>';
  if (kind === 'text')
    art =
      box(0, 0, 360, 640, '#c4c0ff', 0) +
      circle(120, 297, 94 + 20 * Math.sin(t * 3), cream) +
      circle(270, 460 + 58 * Math.cos(t * 2), 120, '#6553d9') +
      label(26, 145, 'One quiet hour.', ink, 36) +
      label(26, 185, 'No notifications.', ink, 33);
  if (kind === 'reaction' || (kind === 'silent' && t < 3))
    art +=
      box(28, 87, 304, 66, cream) +
      label(44, 127, alt ? 'Another notification?' : 'Wait, I can block apps?', ink, 23);
  const screens = {
    budget: ['This month', 'Spending by category', 'Coffee', '$ 84', 'Dining', '$ 132', 'Transit', '$ 58'],
    travel: [
      'London to Rome',
      'Compare flight dates',
      'Monday',
      '£ 165',
      'Tuesday',
      '£ 116',
      'Friday',
      '£ 192',
    ],
    strength: [
      'Training log',
      'Squats · 40 kg',
      'Last week',
      '8 reps',
      'Today',
      '9 reps',
      'Next session',
      'Friday',
    ],
  };
  if (screens[kind]) {
    const [title, sub, ...rows] = screens[kind];
    art = box(0, 0, 360, 640, ink, 0) + label(26, 115, title, cream, 32) + label(26, 160, sub, '#c9c2ff', 20);
    for (let i = 0; i < 3; i++) {
      const y = 211 + 90 * i;
      const selected = t > 0.55 && i === (kind === 'budget' ? 0 : 1);
      art +=
        box(22, y, 316, 74, selected ? '#a2f4ca' : '#393457', 16) +
        label(39, y + 44, rows[2 * i], selected ? ink : cream, 20) +
        label(235, y + 44, rows[2 * i + 1], selected ? ink : cream, 20);
    }
    art += label(26, 540, 'Example data', '#b5aedb', 16);
  }
  return Buffer.from(`<svg width="360" height="640" xmlns="http://www.w3.org/2000/svg">${art}</svg>`);
}
for (const kind of process.argv[3]
  ? process.argv.slice(3)
  : ['creator', 'alternate', 'demo', 'fitness', 'reaction', 'keyed', 'text', 'silent']) {
  const ff = spawn(
    'ffmpeg',
    [
      '-loglevel',
      'error',
      '-y',
      '-f',
      'image2pipe',
      '-framerate',
      '15',
      '-i',
      '-',
      '-pix_fmt',
      'yuv420p',
      '-c:v',
      'libx264',
      '-movflags',
      '+faststart',
      dest + '/' + kind + '.mp4',
    ],
    { stdio: ['pipe', 'inherit', 'inherit'] },
  );
  for (let i = 0; i < 90; i++) {
    const bytes = await sharp(scene(kind, i / 15))
      .png()
      .toBuffer();
    if (!ff.stdin.write(bytes)) await once(ff.stdin, 'drain');
  }
  ff.stdin.end();
  if ((await once(ff, 'exit'))[0]) throw Error(kind);
}
