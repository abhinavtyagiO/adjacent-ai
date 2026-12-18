import { expect, test } from 'vitest';
import { searchActivities } from '../src/features/creatives/activity-search';

test('search finds every eligible activity before grouping creators', () => {
  const mia = { creator: 'm', name: 'Mia' };
  const a = { ...mia, moment: { activity: 'Typing', expression: 'Surprised', environment: 'Studio' } };
  const b = {
    ...mia,
    moment: { activity: 'Checking phone', expression: 'Annoyed', environment: 'Kitchen', props: ['mug'] },
  };
  const c = { creator: 's', name: 'Sam', moment: { expression: 'Annoyed' } };
  const search = (q: string) => searchActivities([a, b, c], q);
  expect(search('  ').creators).toEqual([a, c]);
  expect(search('mia').activities).toEqual([a, b]);
  expect(search('ANNOYED').creators).toEqual([b, c]);
  expect(search('surprised').creators).toEqual([a]);
  expect(search('  MIA  mug KITCHEN phone ').activities).toEqual([b]);
  expect(search('typing annoyed').creators).toEqual([]);
});
