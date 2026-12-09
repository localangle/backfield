import { Save } from 'lucide-react'

import { PageBreadcrumbs, type PageBreadcrumbItem } from '@/components/PageBreadcrumbs'
import { FlowDescriptionField } from '@/components/flow-builder/FlowDescriptionField'
import { FlowTitleRow } from '@/components/flow-builder/FlowTitleRow'
import { Button } from '@/components/ui/button'

type GuidedFlowHeaderProps = {
  breadcrumbItems: PageBreadcrumbItem[]
  graphName: string
  onNameChange: (name: string) => void
  graphDescription: string
  onDescriptionChange: (description: string) => void
  onDescriptionBlurSave?: (description: string) => Promise<void>
  canEdit: boolean
  showCancel: boolean
  cancelDisabled: boolean
  onCancel: () => void
  saving: boolean
  saveDisabled: boolean
  onSave: () => void
}

/** Sticky page header: breadcrumbs, editable title and description, Cancel and Save. */
export default function GuidedFlowHeader({
  breadcrumbItems,
  graphName,
  onNameChange,
  graphDescription,
  onDescriptionChange,
  onDescriptionBlurSave,
  canEdit,
  showCancel,
  cancelDisabled,
  onCancel,
  saving,
  saveDisabled,
  onSave,
}: GuidedFlowHeaderProps) {
  return (
    <div className="sticky top-0 z-10 border-b bg-background">
      <div className="container mx-auto flex items-center justify-between gap-4 px-4 py-4">
        <div className="min-w-0 flex-1 space-y-2">
          <PageBreadcrumbs items={breadcrumbItems} />
          <div>
            <FlowTitleRow alwaysEditable name={graphName} onChange={onNameChange} canEdit={canEdit} />
            <FlowDescriptionField
              value={graphDescription}
              onChange={onDescriptionChange}
              onBlurSave={onDescriptionBlurSave}
              canEdit={canEdit}
              className="mt-1"
            />
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {showCancel ? (
            <Button type="button" variant="outline" onClick={onCancel} disabled={cancelDisabled}>
              Cancel
            </Button>
          ) : null}
          <Button onClick={onSave} disabled={saveDisabled}>
            <Save className="mr-2 h-4 w-4" />
            {saving ? 'Saving…' : 'Save flow'}
          </Button>
        </div>
      </div>
    </div>
  )
}
