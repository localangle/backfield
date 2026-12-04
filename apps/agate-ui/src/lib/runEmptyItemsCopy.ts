import type { Run, S3BatchSummary } from '@/lib/api'

export type RunEmptyItemsCopy = {
  title: string
  description: string
}

export function s3BatchAlreadyProcessedCount(
  s3Batch: S3BatchSummary | null | undefined,
): number {
  if (!s3Batch) return 0
  return Math.max(0, Number(s3Batch.skipped_unchanged) || 0)
}

/** Empty-state copy when a finished run has zero processed items. */
export function runEmptyItemsCopy(run: Pick<Run, 'status' | 's3_batch'>): RunEmptyItemsCopy {
  const alreadyProcessed = s3BatchAlreadyProcessedCount(run.s3_batch)
  const finished =
    run.status === 'completed' ||
    run.status === 'completed_with_errors' ||
    run.status === 'needs_attention'

  if (finished && alreadyProcessed > 0) {
    return {
      title: 'Nothing new to process',
      description:
        alreadyProcessed === 1
          ? 'The file in this folder was already processed successfully. Turn on “Reprocess completed files” in S3 Input if you want to run it once more.'
          : `All ${alreadyProcessed} files in this folder were already processed successfully. Turn on “Reprocess completed files” in S3 Input if you want to run them again.`,
    }
  }

  if (finished && run.s3_batch && run.s3_batch.total_json_objects > 0) {
    return {
      title: 'Nothing new to process',
      description:
        'No new files were ready to run in this folder. Turn on “Reprocess completed files” in S3 Input if you want to re-run files that already completed.',
    }
  }

  return {
    title: 'No Items Processed',
    description: 'This run has no processed items yet.',
  }
}

/** User-facing copy when create-run fails before a run row exists. */
export function createRunFailureCopy(error: unknown): RunEmptyItemsCopy {
  const message = error instanceof Error ? error.message : String(error ?? '')
  if (/No JSON objects found under s3:\/\//i.test(message)) {
    return {
      title: 'Nothing to run',
      description:
        'This folder has no JSON files to process. Add files to the folder, then try again.',
    }
  }
  if (/No new JSON files to process under s3:\/\//i.test(message)) {
    return {
      title: 'Nothing new to process',
      description:
        'Every file in this folder was already processed successfully. Add new files, or turn on “Reprocess completed files” in S3 Input to run them again.',
    }
  }
  if (/No new JSON files with a non-empty text field under s3:\/\//i.test(message)) {
    return {
      title: 'Nothing to run',
      description:
        'None of the new files in this folder have article text to process. Check the files, then try again.',
    }
  }
  if (/Could not read s3:\/\//i.test(message)) {
    return {
      title: 'Folder not available',
      description:
        'We could not open this folder. Check that the bucket and folder exist and that access is set up, then try again.',
    }
  }
  return {
    title: 'Run failed',
    description: 'Failed to create run. Please check the console for details and try again.',
  }
}
