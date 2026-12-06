import {notFound, redirect} from 'next/navigation';
import {WorkspacePage} from '@/features/brands/workspace-page';
import {isUuid} from '@/lib/workflow';

export default async function Section({params, searchParams}: {
  params: Promise<{brandId: string; section: string[]}>;
  searchParams: Promise<{generation?: string | string[]}>;
}) {
  const {brandId, section: [section, ...detail]} = await params;
  if (!isUuid(brandId)) notFound();
  if ((section === 'brand' || section === 'media' || section === 'settings' || section === 'recommendations') && !detail.length) {
    return <WorkspacePage brandId={brandId} section={section} />;
  }
  if ((section === 'research' || section === 'studio') && detail.length === 1 && isUuid(detail[0])) {
    return <WorkspacePage brandId={brandId} section={section} detail={detail} />;
  }
  if (section === 'videos' && (!detail.length || (detail.length === 1 && isUuid(detail[0])))) {
    return <WorkspacePage brandId={brandId} section={section} detail={detail} />;
  }
  if (section === 'productions' && detail.length === 1 && isUuid(detail[0])) {
    return <WorkspacePage brandId={brandId} section="videos" detail={['production', detail[0]]} />;
  }
  if (section === 'captions' && detail.length === 1 && isUuid(detail[0])) {
    return <WorkspacePage brandId={brandId} section="videos" detail={['captions', detail[0]]} />;
  }
  if (section === 'campaigns' && detail.length === 1 && isUuid(detail[0])) {
    const {generation} = await searchParams;
    if (typeof generation === 'string' && isUuid(generation)) {
      redirect(`/workspace/${brandId}/campaigns/${detail[0]}/ideas?generation=${generation}`);
    }
  }
  if (section === 'campaigns' && (
    !detail.length ||
    (detail.length === 1 && (detail[0] === 'new' || isUuid(detail[0]))) ||
    (isUuid(detail[0]) && ((detail.length === 2 && (detail[1] === 'edit' || detail[1] === 'ideas')) ||
      (detail.length === 3 && detail[1] === 'ideas' && isUuid(detail[2]))))
  )) return <WorkspacePage brandId={brandId} section={section} detail={detail} />;
  notFound();
}
