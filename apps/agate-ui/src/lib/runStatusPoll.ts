import type { Run, S3BatchSummary } from '@/lib/api'

function s3BatchFingerprint(batch: S3BatchSummary | null | undefined): string {
  if (!batch) return ''
  return [
    batch.total_json_objects,
    batch.skipped_invalid,
    batch.skipped_cap,
    batch.skipped_unchanged,
    batch.skipped_claim_conflict,
    batch.valid_executed,
  ].join(':')
}

/** Cheap poll dirty-check: avoid JSON.stringify of large run payloads. */
export function runStatusPollFieldsChanged(previous: Run | null, next: Run): boolean {
  if (!previous) return true
  return (
    previous.status !== next.status ||
    previous.updated_at !== next.updated_at ||
    previous.error !== next.error ||
    previous.total_items !== next.total_items ||
    previous.pending_items !== next.pending_items ||
    previous.running_items !== next.running_items ||
    previous.succeeded_items !== next.succeeded_items ||
    previous.failed_items !== next.failed_items ||
    previous.needs_attention_items !== next.needs_attention_items ||
    previous.estimated_ai_cost_total !== next.estimated_ai_cost_total ||
    previous.estimated_ai_cost_total_incomplete !== next.estimated_ai_cost_total_incomplete ||
    previous.flow_changed_since_run !== next.flow_changed_since_run ||
    s3BatchFingerprint(previous.s3_batch) !== s3BatchFingerprint(next.s3_batch)
  )
}

/**
 * Merge a compact status poll into existing run state.
 * Preserves the pinned flow snapshot when the poll omits it.
 */
export function mergeRunStatusPoll(previous: Run | null, polled: Run): Run {
  const snapshot = polled.graph_spec_snapshot_json?.trim()
    ? polled.graph_spec_snapshot_json
    : previous?.graph_spec_snapshot_json
  if (snapshot == null || snapshot === '') {
    return polled
  }
  return { ...polled, graph_spec_snapshot_json: snapshot }
}
