import type { RecolorJob } from '@/lib/recolor-api'

export function getRecolorCompletion(job: RecolorJob) {
  const pending = job.snapshot.colors.flatMap((color) => {
    const trialId = job.approved_trials[color.id]
    if (!trialId) return []
    const occupied = new Set(job.versions.filter((row) => row.color_id === color.id && (
      row.kind === 'photo' || row.kind === 'image' || (row.id === trialId && row.is_final && row.file_url)
    )).map((row) => row.slot_id))
    const slotIds = job.snapshot.slots.filter(({ id }) => !occupied.has(id)).map(({ id }) => id)
    return slotIds.length ? [{ color_id: color.id, color_name: color.name, slot_ids: slotIds }] : []
  })
  return {
    pending,
    viewable: job.versions.some((row) => (row.kind === 'trial' || row.kind === 'image') && row.status === 'ready' && Boolean(row.file_url)),
  }
}
