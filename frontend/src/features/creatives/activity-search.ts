type Activity = {
  creator: string;
  name: string;
  moment: Record<string, unknown>;
};

export function searchActivities<T extends Activity>(eligible: T[], query: string) {
  const tokens = query.trim().toLowerCase().split(/\s+/);
  const activities = eligible.filter(({ name, moment }) => {
    const text = [
      name,
      moment.activity,
      moment.expression,
      moment.environment,
      moment.emotion,
      moment.props,
      moment.movement,
      moment.framing,
      moment.camera,
      moment.transition,
      moment.contexts,
    ]
      .flat()
      .join(' ')
      .toLowerCase();
    return tokens.every((token) => text.includes(token));
  });
  const people = new Map<string, T>();
  for (const row of activities) if (!people.has(row.creator)) people.set(row.creator, row);
  return { activities, creators: Array.from(people.values()) };
}
