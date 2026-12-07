import type { BookingInterrupt, ProposalAction } from "../hooks/useAgentStream";
import { Button } from "./Button";
import "./ConfirmButtons.css";

export function ConfirmButtons({
  interrupt,
  onConfirm,
  expired,
  offline = false,
  disabled = false,
}: {
  interrupt: BookingInterrupt;
  onConfirm: (action: ProposalAction) => void;
  expired: boolean;
  offline?: boolean;
  disabled?: boolean;
}) {
  const { summary, kind, actions } = interrupt.value;
  const blocked = expired || offline || disabled;
  const approveStyle = kind === "cancel" ? "danger" : "primary";
  return (
    <div className="confirm" role="group" aria-label="Xác nhận đề xuất">
      {expired ? (
        <p className="confirm__msg confirm__msg--expired" role="status">
          Đề xuất đã hết hạn, anh chị nhắn lại giúp em
        </p>
      ) : offline ? (
        <p className="confirm__msg confirm__msg--expired" role="status">
          Đang mất mạng, anh chị chờ chút rồi bấm lại nhé
        </p>
      ) : (
        <p className="confirm__msg">{summary}</p>
      )}
      <div className="confirm__col">
        {actions.map(({ action, label }) => (
          <Button
            key={action}
            type="button"
            variant={action === "approve" ? approveStyle : "ghost"}
            disabled={blocked}
            onClick={() => onConfirm(action)}
          >
            {label}
          </Button>
        ))}
      </div>
    </div>
  );
}
