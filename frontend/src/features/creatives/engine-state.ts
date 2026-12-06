import type {Regenerate, RunSummary, WorkspacePlan, WorkspaceRun} from '@/api/generated/workspace';
import {isActive} from '@/lib/workflow';

export function runMessage(run: RunSummary) {
  if (run.status === 'PENDING') return {title: 'Waiting to start', detail: 'Your request is saved. You can leave and come back.'};
  if (run.status === 'RUNNING') return run.stage === 'EVALUATOR'
    ? {title: 'Reviewing creative options', detail: 'We’re checking the message, footage and timing together.'}
    : {title: 'Finding a story and footage', detail: 'We’re looking for ideas that fit your brand and the available media.'};
  switch (run.outcome) {
    case 'READY': return {title: 'Creative options ready', detail: 'Play available videos or review a plan before rendering.'};
    case 'NEEDS_REVIEW': return {title: 'Review before rendering', detail: 'Check the captions, claims and footage before making a video.'};
    case 'PARTIAL': return {title: 'Partial results saved', detail: 'The run stopped early. Saved ideas are available for inspection.'};
    case 'NO_ELIGIBLE_MEDIA': return {title: 'No eligible footage', detail: 'This run stopped before generating ideas. Upload footage you have permission to use for this brand, or ask your library manager to approve suitable shared footage.'};
    case 'NO_CREATIVE_FIT': return {title: 'No strong match this time', detail: 'Try a different audience, message or mix of footage.'};
    case 'INSUFFICIENT_EVIDENCE': return {title: 'More brand information needed', detail: 'Review the saved brand profile before starting another run.'};
    case 'PREFLIGHT_READY': return {title: 'Sources ready', detail: 'This request checked available material without generating creative.'};
    default: return {title: 'Generation could not finish', detail: 'Previous results are still saved. Check your connection or start a fresh run when ready.'};
  }
}

export function runPoll(run?: WorkspaceRun) {
  return isActive(run?.status) || run?.renders.some(render => isActive(render.status)) ? 2000 : false;
}

export function initialPlan(run: WorkspaceRun, renderId?: string) {
  const exact = run.renders.find(item => item.id === renderId);
  const render = exact
    ?? run.renders.find(item => isActive(item.status))
    ?? run.renders.find(item => item.playback)
    ?? run.renders[0];
  const latestEdit = !exact && render && !isActive(render.status)
    ? run.plans.find(plan => plan.plan_id === render.plan_id && plan.can_edit && plan.revision > render.plan_revision)
    : undefined;
  return latestEdit
    ?? run.plans.find(plan => plan.plan_id === render?.plan_id && plan.revision === render.plan_revision)
    ?? run.plans.find(plan => plan.can_edit)
    ?? run.plans[0];
}

export const planKey = (plan: Pick<WorkspacePlan, 'plan_id' | 'revision'>) => `${plan.plan_id}/${plan.revision}`;

export function planChanges(plan: WorkspacePlan, data: {
  captions: string[]; captionY: number; replacements: Record<string, string>; mute: boolean;
}): Regenerate | undefined {
  const captionEdits = plan.captions.flatMap((caption, index) => {
    const text = data.captions[index]?.trim();
    return text && text !== caption.text ? [{beat_index: caption.beat_index, text}] : [];
  });
  const replaceMedia = Object.fromEntries(plan.media.flatMap(media => {
    const ref = data.replacements[media.role];
    return media.alternatives.some(option => option.ref === ref) ? [[media.role, ref]] : [];
  }));
  if (!captionEdits.length && !Object.keys(replaceMedia).length && data.captionY === plan.caption_y && !data.mute) return;
  return {
    expected_revision: plan.revision,
    caption_edits: captionEdits,
    replace_media: replaceMedia,
    caption_y: data.captionY === plan.caption_y ? undefined : data.captionY,
    mute_audio: data.mute,
  };
}
