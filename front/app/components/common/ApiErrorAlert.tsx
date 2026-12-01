import { Alert, Button } from "antd";
import { formatApiError } from "~/lib/apiError";

interface ApiErrorAlertProps {
  error: unknown;
  onRetry: () => void;
  title?: string;
  retrying?: boolean;
}

/** Shown when a list query failed, instead of an empty table. */
export function ApiErrorAlert({
  error,
  onRetry,
  title = "データを取得できませんでした",
  retrying,
}: ApiErrorAlertProps) {
  return (
    <Alert
      type="error"
      showIcon
      message={title}
      description={formatApiError(error)}
      action={
        <Button danger size="small" onClick={onRetry} loading={retrying}>
          再試行
        </Button>
      }
    />
  );
}
