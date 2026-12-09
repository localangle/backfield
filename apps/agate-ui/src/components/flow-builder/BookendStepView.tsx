import type { CSSProperties, ReactNode } from 'react'

import BookendChooser from '@/components/flow-builder/BookendChooser'
import { STEP_CHOOSER_COPY } from '@/lib/flowBuilderSteps'

type BookendStepViewProps = {
  kind: 'input' | 'output'
  showChooser: boolean
  onSelectType: (type: string) => void
  canvasFrameStyle: CSSProperties | undefined
  /** Canvas shown once the source or destination is chosen. */
  canvas: ReactNode
}

/** Source (step 1) or destination (step 2): a type chooser, then the canvas once chosen. */
export default function BookendStepView({
  kind,
  showChooser,
  onSelectType,
  canvasFrameStyle,
  canvas,
}: BookendStepViewProps) {
  const copy = STEP_CHOOSER_COPY[kind]
  return (
    <div className="flex h-full flex-col">
      {showChooser && (
        <div className="flex-1 overflow-y-auto px-4 py-6">
          {copy && (
            <div className="mx-auto my-12 max-w-4xl px-4 text-center">
              <h2 className="text-2xl font-semibold">{copy.title}</h2>
              <p className="mx-auto mt-1 max-w-2xl text-sm text-muted-foreground">
                {copy.description}
              </p>
            </div>
          )}
          <BookendChooser kind={kind} onSelect={onSelectType} />
        </div>
      )}
      {canvas && (
        <div
          className="relative min-h-0 flex-1 transition-[margin] duration-300"
          style={canvasFrameStyle}
        >
          {canvas}
        </div>
      )}
    </div>
  )
}
