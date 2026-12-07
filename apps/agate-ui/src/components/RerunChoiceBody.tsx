import { Button } from "@/components/ui/button"
import type { RerunChoiceContent, RerunChoiceOption } from "@/lib/rerunChoice"

type RerunChoiceBodyProps = {
  content: RerunChoiceContent
  onChoose: (choice: "primary" | "secondary") => void
}

function OptionCard({
  option,
  onChoose,
}: {
  option: RerunChoiceOption
  onChoose: () => void
}) {
  return (
    <div className="flex flex-col gap-3 rounded-lg border p-4">
      <div>
        <h3 className="text-sm font-semibold">{option.heading}</h3>
        <p className="mt-1 text-sm text-muted-foreground">{option.detail}</p>
      </div>
      {option.changes && option.changes.length > 0 ? (
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            What changed
          </p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-sm">
            {option.changes.map((change) => (
              <li key={change}>{change}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="space-y-1 text-sm text-muted-foreground">
        {option.effects.map((effect) => (
          <p key={effect}>{effect}</p>
        ))}
      </div>
      <Button
        type="button"
        className="mt-auto"
        variant={option.replacesData ? "destructive" : "default"}
        onClick={onChoose}
      >
        {option.actionLabel}
      </Button>
    </div>
  )
}

/** Side-by-side comparison of the flow a run used and the flow as it is saved now. */
export function RerunChoiceBody({ content, onChoose }: RerunChoiceBodyProps) {
  return (
    <div className="space-y-3">
      {content.note ? <p className="text-sm text-muted-foreground">{content.note}</p> : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <OptionCard option={content.original} onChoose={() => onChoose("primary")} />
        <OptionCard option={content.updated} onChoose={() => onChoose("secondary")} />
      </div>
    </div>
  )
}
