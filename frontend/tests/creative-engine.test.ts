import {describe, expect, it} from 'vitest';
import type {WorkspacePlan, WorkspaceRun} from '@/api/generated/workspace';
import {canTryAnotherDirection, initialPlan, planChanges, runMessage, runPoll} from '@/features/creatives/engine-state';

const plan: WorkspacePlan = {
  plan_id: 'plan', revision: 2, state: 'NEEDS_REVIEW', approved: false,
  needs_claim_review: true, can_render_without_review: false, recommendation_status: null, can_edit: true, purpose: 'Help students plan',
  audience: 'Students', hook: 'Make room for study', payoff: 'Plan your study interval',
  duration_seconds: 3.5,
  captions: [{beat_index: 0, text: 'Make room for study'}, {beat_index: 3, text: 'Plan your study interval'}],
  caption_y: 0.25, has_sound: true,
  media: [{role: 'BACKGROUND', selected: {ref: 'b1', thumbnail_url: null},
    alternatives: [{ref: 'b2', thumbnail_url: null}]}],
};
const run: WorkspaceRun = {
  id: 'run', brand_id: 'brand', campaign_id: null, brand_revision: 1, brief_revision: null,
  current: true, entry_point: 'ONBOARDING', intended_use: 'PRIVATE_DRAFT', stage: 'DONE',
  status: 'FINISHED', outcome: 'PARTIAL', created_at: '', finished_at: '', plans: [plan], renders: [],
};

describe('creative engine review state', () => {
  it('distinguishes partial results, rights problems and a poor creative fit', () => {
    expect(runMessage(run).title).toBe('Creative review didn’t finish');
    expect(runMessage({...run, outcome: 'NO_ELIGIBLE_MEDIA'}).title).toBe('No eligible footage');
    expect(runMessage({...run, outcome: 'NO_CREATIVE_FIT'}).title).toBe('No strong match this time');
    expect(runMessage({...run, outcome: 'BACKGROUND_REQUIRED'}).title).toBe('A background is needed');
    expect(runMessage({...run, outcome: 'MEDIA_UNAVAILABLE'}).title).toBe('We couldn’t access the footage');
    expect(runMessage({...run, outcome: 'MODEL_OUTPUT_INVALID'}).title).toBe('The creative service returned an unusable result');
    expect(runMessage({...run, outcome: 'PLAN_VALIDATION_FAILED'}).title).toBe('The ideas need a different treatment');
    expect(runMessage({...run, status: 'RUNNING', stage: 'RECOVERY'}).title).toBe('Trying a different creative direction');
    expect(canTryAnotherDirection('PLAN_VALIDATION_FAILED')).toBe(true);
    expect(canTryAnotherDirection('NO_ELIGIBLE_MEDIA')).toBe(false);
  });

  it('continues polling when a finished creative run still has a render in progress', () => {
    const render = {id: 'job', plan_id: 'plan', plan_revision: 2, status: 'RUNNING',
      created_at: '', playback: null} as const;
    expect(runPoll({...run, renders: [render]})).toBe(2000);
    expect(runPoll({...run, renders: [{...render, status: 'FAILED'}]})).toBe(false);
  });

  it('opens the exact historical revision for a saved video', () => {
    const original = {...plan, revision: 1, can_edit: false};
    const render = {id: 'job', plan_id: 'plan', plan_revision: 1, status: 'SUCCEEDED',
      created_at: '', playback: null} as const;
    expect(initialPlan({...run, plans: [plan, original], renders: [render]}, 'job')).toEqual(original);
  });

  it('submits only changed captions by original beat index and valid saved media choices', () => {
    const data = {captionY: plan.caption_y, captions: ['Make room for study', '  Study time  '],
      replacements: {BACKGROUND: 'b2', FOREGROUND: 'm1'}, mute: false};
    expect(planChanges(plan, data)).toEqual({
      expected_revision: 2, caption_edits: [{beat_index: 3, text: 'Study time'}],
      replace_media: {BACKGROUND: 'b2'}, caption_y: undefined, mute_audio: false,
    });
    expect(planChanges(plan, {...data, captions: plan.captions.map(item => item.text), replacements: {}})).toBeUndefined();
  });
});
