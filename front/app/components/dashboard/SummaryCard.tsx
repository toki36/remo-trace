import { Card, Col, Statistic } from "antd";
import type { KeyboardEvent, ReactNode } from "react";

interface SummaryCardProps {
  title: string;
  value: number;
  icon?: ReactNode;
  onClick?: () => void;
  loading?: boolean;
}

export function SummaryCard({
  title,
  value,
  icon,
  onClick,
  loading,
}: SummaryCardProps) {
  // クリックできるカードは、キーボードでも同じ遷移ができるようにする。
  const interactive = typeof onClick === "function";
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Enter" && event.key !== " ") {
      return;
    }
    event.preventDefault();
    onClick?.();
  };

  return (
    <Col xs={24} sm={12} md={6}>
      <Card
        hoverable={interactive}
        onClick={onClick}
        loading={loading}
        role={interactive ? "button" : undefined}
        tabIndex={interactive ? 0 : undefined}
        onKeyDown={interactive ? handleKeyDown : undefined}
        // 読み込み中はタイトルが描画されないため、ボタンの名前を明示する。
        aria-label={interactive ? `${title} を開く` : undefined}
        className={interactive ? "summary-card-clickable" : undefined}
      >
        <Statistic
          title={title}
          value={value}
          prefix={icon}
          styles={{ content: { fontSize: 28 } }}
        />
      </Card>
    </Col>
  );
}
