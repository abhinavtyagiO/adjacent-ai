import 'server-only';

const uuid = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
const brand = `/brands/${uuid}`;
const campaign = `/campaigns/${uuid}`;
const concept = `/concepts/${uuid}`;
const spec = `/video-specs/${uuid}`;
const render = `/renders/${uuid}`;
const production = `/productions/${uuid}`;
const pagination = ['limit', 'offset'];
const mediaFilters = [
  'q', 'media_type', 'orientation', 'min_width', 'min_height', 'min_duration', 'purpose', 'search_pixabay',
];

type Method = 'GET' | 'POST' | 'PATCH';
type Policy = {path: RegExp; methods: Method[]; query: string[]; upload: boolean; media: boolean; receipt: boolean};

function allow(path: string, methods: Method[], query: string[] = [], options?: {upload?: boolean; media?: boolean; receipt?: boolean}): Policy {
  return {path: new RegExp(`^/v1${path}$`), methods, query,
    upload: options?.upload ?? false, media: options?.media ?? false, receipt: options?.receipt ?? false};
}

const policies = [
  allow(`${brand}/ugc`, ['GET','POST'], ['campaign','commercial']),
  allow(`${brand}/ugc/openings`, ['GET','POST']),
  allow(`${brand}/ugc/decision`, ['POST']),
  allow(`${brand}/ugc/hooks`, ['POST']),
  allow(`${brand}/ugc/hooks/${uuid}`, ['GET']),
  allow(`${brand}/ugc/drafts/${uuid}`, ['GET']),
  allow(`${brand}/ugc/media/${uuid}`, ['GET'], ['campaign','commercial'], {media:true}),
  allow(`${brand}/ugc/demo`, ['POST'], ['owned','commercial','feature','activity','problem','benefit','start_ms','end_ms'], {upload:true}),
  allow(`${brand}/social/connections`, ['GET']),
  allow(`${brand}/social/ads`, ['GET', 'POST']),
  allow(`${brand}/social/ads/delivery-access`, ['GET']),
  allow(`${brand}/social/ads/assets`, ['GET'], ['connection_id']),
  allow(`${brand}/social/ads/eligibility/${uuid}`, ['GET']),
  allow(`${brand}/social/ads/${uuid}/delivery`, ['GET']),
  allow(`${brand}/social/ads/${uuid}/(?:pause|activate)`, ['POST']),
  allow(`${brand}/social/reels`, ['GET', 'POST'], ['render_id']),
  allow(`${brand}/social/reels/eligibility/${uuid}`, ['GET']),
  allow(`${brand}/social/reels/${uuid}/(?:reschedule|cancel)`, ['POST']),
  allow(`${brand}/social/(?:connections/(?:start|finish)|bindings)`, ['POST']),
  allow(`${brand}/social/connections/${uuid}/(?:refresh|disconnect)`, ['POST']),
  allow('/brands', ['GET', 'POST'], pagination),
  allow(brand, ['GET']),
  allow(`${brand}/extractions`, ['GET', 'POST'], pagination),
  allow(`/(?:extractions|marketing-enrichments)/${uuid}`, ['GET']),
  allow(`${brand}/profile`, ['GET', 'PATCH']),
  allow(`${brand}/(?:profile/confirm|marketing-enrichments)`, ['POST']),
  allow(`${brand}/(?:offerings|sources)`, ['GET']),
  allow(`${brand}/catalog`, ['GET'], [...pagination, 'category', 'linked_only']),
  allow(`${brand}/campaigns`, ['GET', 'POST'], pagination),
  allow(`${brand}/recommendation-runs`, ['GET', 'POST'], pagination),
  allow(campaign, ['GET']),
  allow(`${campaign}/brief`, ['PATCH']),
  allow(`${campaign}/generations`, ['GET', 'POST'], pagination),
  allow(`${campaign}/creative-runs`, ['GET', 'POST'], pagination),
  allow(`/creative-runs/${uuid}/workspace`, ['GET']),
  allow(`/creative-runs/${uuid}/media/[mba][1-9][0-9]{0,3}/thumbnail`, ['GET'], [], {media: true}),
  allow(`/creative-plans/${uuid}/revisions`, ['POST'], [], {receipt: true}),
  allow(`/creative-plans/${uuid}/revisions/[1-9][0-9]{0,8}/(?:approve|renders)`, ['POST'], [], {receipt: true}),
  allow(`/creative-plans/${uuid}/revisions/[1-9][0-9]{0,8}/feedback`, ['PATCH']),
  allow(`/creative-generations/${uuid}`, ['GET']),
  allow(`${campaign}/research/${uuid}`, ['GET']),
  allow(`${campaign}/(?:concepts|shortlist)`, ['GET'], [...pagination, 'job_id']),
  allow(concept, ['GET', 'PATCH']),
  allow(`${concept}/approve`, ['POST']),
  allow(`${concept}/handoff`, ['GET']),
  allow(`${concept}/productions`, ['GET', 'POST'], pagination),
  allow(production, ['GET']),
  allow(`${production}/regenerate`, ['POST']),
  allow(`${brand}/media`, ['GET'], pagination),
  allow(`${brand}/media`, ['POST'], ['purpose', 'confirm_rights', 'description', 'tags'], {upload: true}),
  allow(`${brand}/media/search`, ['GET'], mediaFilters),
  allow(`${brand}/media/pixabay`, ['POST']),
  allow(`${brand}/media/${uuid}`, ['GET']),
  allow(`${brand}/media/${uuid}/thumbnail`, ['GET'], [], {media: true}),
  allow(`${concept}/video-specs`, ['POST']),
  allow(spec, ['GET', 'PATCH']),
  allow(`${spec}/media/${uuid}`, ['GET'], [], {media: true}),
  allow(`${spec}/(?:renders|caption-render)`, ['POST']),
  allow(`${brand}/renders`, ['GET'], [...pagination, 'status', 'spec_id', 'render_id']),
  allow(render, ['GET']),
  allow(`${render}/preview`, ['GET'], [], {media: true}),
  allow(`${render}/video`, ['GET'], ['download'], {media: true}),
];

// Match both the HTTP method and the full path before forwarding the server-side bearer token.
export function workflowRequest(method: Method, parts: string[], params: URLSearchParams) {
  const path = '/' + parts.join('/');
  if (parts.some(part => !part || part.includes('/') || part.includes('\\'))) return null;
  const policy = policies.find(rule => rule.methods.includes(method) && rule.path.test(path));
  if (!policy) return null;
  const query = new URLSearchParams();
  for (const key of policy.query) {
    const value = params.get(key);
    if (value !== null) query.set(key, value);
  }
  if (policy.receipt) query.set('receipt_only', 'true');
  return {path: query.size ? `${path}?${query}` : path, upload: policy.upload, media: policy.media};
}

export function backendOrigin() {
  const value = process.env.ADJACENT_API_URL || 'http://127.0.0.1:8000';
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.pathname !== '/' || url.search || url.hash) {
    throw new Error('Invalid API origin');
  }
  return url.origin;
}
