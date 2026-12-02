import { useState } from "react";
import { Button, Card, Form, Input, Typography, message } from "antd";
import { LockOutlined } from "@ant-design/icons";
import { useNavigate, useSearchParams } from "react-router";

import { login } from "~/services/backendApiClient";
import { formatApiError } from "~/lib/apiError";
import { safeNextPath } from "~/lib/auth";

const { Title, Paragraph } = Typography;

export function LoginPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [submitting, setSubmitting] = useState(false);

  const onFinish = async ({ password }: { password: string }) => {
    setSubmitting(true);
    try {
      await login(password);
      navigate(safeNextPath(searchParams.get("next")), { replace: true });
    } catch (error) {
      message.error(formatApiError(error));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 24,
      }}
    >
      <Card style={{ width: "100%", maxWidth: 400 }}>
        <Title level={1} style={{ fontSize: 24, marginBottom: 8 }}>
          ログイン
        </Title>
        <Paragraph type="secondary">
          Remo-Trace の管理画面を使うにはパスワードを入力してください。
        </Paragraph>
        <Form layout="vertical" onFinish={onFinish} requiredMark={false}>
          <Form.Item
            label="パスワード"
            name="password"
            rules={[{ required: true, message: "パスワードを入力してください" }]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              autoComplete="current-password"
              autoFocus
            />
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={submitting}>
            ログイン
          </Button>
        </Form>
      </Card>
    </div>
  );
}
