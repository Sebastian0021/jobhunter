import { AiSettingsPanel } from "@/components/ai/ai-settings-panel"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import type { AiSettingsPublicView } from "@/lib/ai-api"

interface AiSettingsDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  userId: string
  onStatusChanged?: (view: AiSettingsPublicView) => void
}

export function AiSettingsDialog({
  open,
  onOpenChange,
  userId,
  onStatusChanged,
}: AiSettingsDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Configurar IA</DialogTitle>
          <DialogDescription>
            Configurá tu proveedor BYOK (OpenCode Go, OpenAI-compatible o Anthropic) para scoring
            y tailoring nativo desde el panel.
          </DialogDescription>
        </DialogHeader>

        {open && (
          <AiSettingsPanel
            userId={userId}
            onSaved={(view) => onStatusChanged?.(view)}
            onCancel={() => onOpenChange(false)}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}
