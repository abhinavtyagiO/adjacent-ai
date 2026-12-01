'use client';

import {useMutation, useQueryClient} from '@tanstack/react-query';
import Link from 'next/link';
import {useRouter} from 'next/navigation';
import {useState} from 'react';
import {
  createProduction, getGetProductionQueryKey, getListProductionsQueryKey, useListProductions,
  type ConceptRecord,
} from '@/api/generated/workspace';
import {Dialog, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {workspaceHref} from '@/features/brands/labels';
import {isActive} from '@/lib/workflow';

export function GenerateVideoAction({brandId, idea, reload}: {
  brandId: string; idea: Pick<ConceptRecord, 'id' | 'revision'>; reload: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const router = useRouter();
  const cache = useQueryClient();
  const productions = useListProductions(idea.id);
  const latest = productions.data?.items.find(row =>
    row.brand_id === brandId && row.concept_id === idea.id && row.concept_revision === idea.revision,
  );
  const generate = useMutation({
    mutationFn: () => createProduction(idea.id, {
      expected_concept_revision: idea.revision,
      confirm_media_use: authorized,
    }),
    onSuccess: job => {
      cache.setQueryData(getGetProductionQueryKey(job.id), job);
      void cache.invalidateQueries({queryKey: getListProductionsQueryKey(idea.id)});
      router.push(workspaceHref(brandId, `productions/${job.id}`));
    },
  });

  if (latest && !open) {
    const label = latest.status === 'SUCCEEDED' ? 'View video'
      : isActive(latest.status) ? 'View video progress' : 'View video job';
    return <Button asChild><Link href={workspaceHref(brandId, `productions/${latest.id}`)}>{label}</Link></Button>;
  }

  function close() {
    setAuthorized(false);
    if (!generate.isPending) generate.reset();
    setOpen(false);
  }

  return <>
    <Button disabled={productions.isPending || generate.isPending} onClick={() => setOpen(true)}>Generate video</Button>
    {open && <Dialog title="Generate video" close={close}>
      <form className="workflow-form" onSubmit={event => {
        event.preventDefault();
        if (authorized && !generate.isPending) generate.mutate();
      }}>
        <p>Adjacent AI will choose eligible media from your library or Pixabay and render your approved captions.</p>
        <label className="workflow-check">
          <input type="checkbox" checked={authorized} disabled={generate.isPending}
            onChange={event => setAuthorized(event.target.checked)} />
          <span>I authorize Adjacent AI to use eligible media for this video.</span>
        </label>
        <p className="text-sm text-muted-foreground">
          This covers library assets marked for campaign use and licensed Pixabay stock, including later versions of this approved concept.
        </p>
        <Problem error={generate.error} reload={reload} />
        <Button type="submit" disabled={!authorized || generate.isPending}>
          {generate.isPending ? 'Starting…' : 'Generate video'}
        </Button>
      </form>
    </Dialog>}
  </>;
}
