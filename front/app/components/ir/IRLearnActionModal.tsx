import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Collapse,
  Descriptions,
  Input,
  InputNumber,
  Modal,
  Space,
  Spin,
  Typography,
  message,
} from "antd";
import { useConfirmIRLearning } from "~/hooks/useIRController";
import { sessionToStop, type LearnPhase } from "./learnSession";
import {
  getIRLearningStatus,
  startIRLearning,
  stopIRLearning,
  type ApiHttpError,
} from "~/services/backendApiClient";
import type { IRLearnCapture } from "~/types/backendApi";

const { Text } = Typography;

interface IRLearnActionModalProps {
  applianceId: string;
  open: boolean;
  onClose: () => void;
  relayMode?: boolean;
}

export function IRLearnActionModal({
  applianceId,
  open,
  onClose,
  relayMode = false,
}: IRLearnActionModalProps) {
  const confirmLearning = useConfirmIRLearning();
  const [timeoutSeconds, setTimeoutSeconds] = useState<number | null>(60);
  const [name, setName] = useState("");
  const [repeat, setRepeat] = useState<number | null>(1);
  const [timeoutError, setTimeoutError] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const [repeatError, setRepeatError] = useState<string | null>(null);

  const [phase, setPhase] = useState<LearnPhase>("idle");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [capture, setCapture] = useState<IRLearnCapture | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  const deadlineRef = useRef<number | null>(null);
  const deadlineTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 停止中のセッション。完了するまで次の学習を開始しない。
  const stopPending = useRef<{
    id: string;
    promise: Promise<boolean>;
  } | null>(null);
  // 開始済みで、停止が確認できていないセッション。
  const activeSessionRef = useRef<string | null>(null);
  // 学習の試行（開始〜終了）ごとの世代。古い応答を無視するために使う。
  const attemptRef = useRef(0);
  // status を取得中の試行。同時に1件だけにし、試行をまたいで解除しない。
  const statusInFlight = useRef<number | null>(null);
  // アンマウント時にも最新の状態を参照できるようにする。
  const sessionRef = useRef<{ id: string | null; phase: LearnPhase }>({
    id: null,
    phase: "idle",
  });

  useEffect(() => {
    sessionRef.current = { id: sessionId, phase };
  }, [sessionId, phase]);

  // 応答待ちの間にアンマウントされたかを判定する。
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // 応答待ちの間に閉じられたかを判定する。
  const openRef = useRef(open);
  openRef.current = open;

  const clearPolling = useCallback(() => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current);
      pollTimer.current = null;
    }
  }, []);

  const clearDeadlineTimer = useCallback(() => {
    if (deadlineTimer.current) {
      clearTimeout(deadlineTimer.current);
      deadlineTimer.current = null;
    }
  }, []);

  const stopLearning = useCallback(
    (id: string) => {
      // 同じセッションの停止は1回だけ投げ、完了を待てるようにする。
      if (stopPending.current?.id === id) {
        return stopPending.current.promise;
      }
      // 失敗しても reject せず false を返す。呼び出し側は再送を判断できる。
      const promise = stopIRLearning(applianceId, id).then(
        () => {
          if (stopPending.current?.id === id) {
            stopPending.current = null;
          }
          if (activeSessionRef.current === id) {
            activeSessionRef.current = null;
          }
          return true;
        },
        (err) => {
          // 保留を解除し、次の開始時に停止を再送できるようにする。
          if (stopPending.current?.id === id) {
            stopPending.current = null;
          }
          // HTTP 404 はすでに終了済みとして扱う（文言は実装依存のため status で判定）。
          const alreadyEnded = (err as ApiHttpError | null)?.status === 404;
          if (alreadyEnded && activeSessionRef.current === id) {
            activeSessionRef.current = null;
          }
          return alreadyEnded;
        },
      );
      stopPending.current = { id, promise };
      return promise;
    },
    [applianceId],
  );

  const reset = useCallback(() => {
    clearPolling();
    clearDeadlineTimer();
    deadlineRef.current = null;
    attemptRef.current += 1;
    statusInFlight.current = null;
    setPhase("idle");
    setSessionId(null);
    setCapture(null);
    setErrorMessage(null);
    setTimeoutSeconds(60);
    setName("");
    setRepeat(1);
    setTimeoutError(null);
    setNameError(null);
    setRepeatError(null);
  }, [clearPolling, clearDeadlineTimer]);

  useEffect(() => {
    if (open) {
      reset();
    }
  }, [open, reset]);

  const timeoutMessage = relayMode
    ? "信号を受信できませんでした（タイムアウト）。home-relay が動いているか、家のESP32が学習モードに入れるか確認して再試行してください。"
    : "信号を受信できませんでした（タイムアウト）。再試行してください。";

  // キャンセル以外の経路（親の再レンダーなど）で閉じられたときも、学習をベストエフォートで止める。
  useEffect(() => {
    if (open) {
      return;
    }
    clearPolling();
    clearDeadlineTimer();
    // 閉じた後に届く開始応答や status 応答を無効にする。
    attemptRef.current += 1;
    statusInFlight.current = null;
    const session = sessionToStop(sessionId, phase);
    if (session) {
      stopLearning(session);
    }
  }, [open, sessionId, phase, clearPolling, clearDeadlineTimer, stopLearning]);

  // 画面離脱（アンマウント）でも、学習が残らないように止める。
  useEffect(() => {
    return () => {
      clearDeadlineTimer();
      attemptRef.current += 1;
      statusInFlight.current = null;
      const session = sessionToStop(sessionRef.current.id, sessionRef.current.phase);
      if (session) {
        stopLearning(session);
      }
    };
  }, [clearDeadlineTimer, stopLearning]);

  // 学習を中断してエラー表示にし、開始済みのセッションはベストエフォートで止める。
  const failLearning = useCallback(
    (message: string, sessionAlreadyEnded = false) => {
      clearPolling();
      clearDeadlineTimer();
      deadlineRef.current = null;
      statusInFlight.current = null;
      // 後から届く captured や取得失敗の応答を受け付けない。
      sessionRef.current = { id: sessionRef.current.id, phase: "error" };
      const session = sessionRef.current.id;
      if (sessionAlreadyEnded) {
        // 期限切れ・idle・error はバックエンド側で終了済み。停止待ちにしない。
        activeSessionRef.current = null;
      }
      if (session) {
        stopLearning(session);
      }
      setErrorMessage(message);
      setPhase("error");
    },
    [clearPolling, clearDeadlineTimer, stopLearning],
  );

  const handleStart = async () => {
    if (
      timeoutSeconds === null ||
      timeoutSeconds < 5 ||
      timeoutSeconds > 120
    ) {
      setTimeoutError("5〜120秒で入力してください");
      return;
    }
    setTimeoutError(null);
    const attempt = ++attemptRef.current;
    setPhase("starting");
    setErrorMessage(null);
    try {
      // 停止が終わる前に開始すると旧セッションと競合するため、完了を待つ。
      // 停止に失敗したら開始せず、再試行で停止を再送する。
      const previousSession =
        activeSessionRef.current ?? stopPending.current?.id ?? null;
      if (previousSession) {
        const stopped = await stopLearning(previousSession);
        if (
          attempt !== attemptRef.current ||
          !mountedRef.current ||
          !openRef.current
        ) {
          return;
        }
        if (!stopped) {
          setErrorMessage(
            "前の学習を停止できませんでした。再試行して停止をやり直してください。",
          );
          setPhase("error");
          return;
        }
      }
      const session = await startIRLearning(applianceId, timeoutSeconds);
      if (attempt !== attemptRef.current || !mountedRef.current || !openRef.current) {
        // 画面を離れた・閉じた後に応答が届いた場合も、開始した学習を止める。
        // 停止に失敗しても、次の開始で再送できるよう ID を残す。
        if (!activeSessionRef.current) {
          activeSessionRef.current = session.sessionId;
        }
        stopLearning(session.sessionId);
        return;
      }
      activeSessionRef.current = session.sessionId;
      setSessionId(session.sessionId);
      const deadline =
        Date.now() + timeoutSeconds * 1000 + (relayMode ? 20_000 : 5_000);
      deadlineRef.current = deadline;
      // status の取得が返らなくても期限でタイムアウトさせる。
      clearDeadlineTimer();
      deadlineTimer.current = setTimeout(() => {
        if (attempt !== attemptRef.current) return;
        if (sessionRef.current.phase !== "learning") return;
        failLearning(timeoutMessage);
      }, Math.max(0, deadline - Date.now()));
      setPhase("learning");
    } catch (err) {
      if (attempt !== attemptRef.current || !mountedRef.current) {
        return;
      }
      setErrorMessage(
        err instanceof Error ? err.message : "学習の開始に失敗しました",
      );
      setPhase("error");
    }
  };

  const pollStatus = useCallback(async () => {
    // 期限は取得中でも判定する（未完了の status で止まらない）。
    if (deadlineRef.current !== null && Date.now() > deadlineRef.current) {
      failLearning(timeoutMessage);
      return;
    }
    // 前の status が終わるまで次を投げない（応答の追い越しを防ぐ）。
    if (statusInFlight.current !== null) return;
    const attempt = attemptRef.current;
    statusInFlight.current = attempt;
    try {
      const session = await getIRLearningStatus(applianceId);
      // 閉じた・再試行した後の古い応答は保存画面を上書きしない。
      if (attempt !== attemptRef.current) return;
      if (sessionRef.current.phase !== "learning") return;
      if (
        session.sessionId &&
        sessionRef.current.id &&
        session.sessionId !== sessionRef.current.id
      ) {
        return;
      }
      if (session.state === "captured" && session.capture) {
        clearPolling();
        clearDeadlineTimer();
        setSessionId(session.sessionId);
        setCapture(session.capture);
        setPhase("captured");
        return;
      }
      if (
        session.state === "timeout" ||
        session.state === "idle" ||
        session.state === "error"
      ) {
        // バックエンド側で終了済みなので、停止待ちにはしない。
        failLearning(timeoutMessage, true);
      }
      // state === "learning" は継続してポーリングする。
    } catch (err) {
      if (attempt !== attemptRef.current) return;
      // 期限切れなどで画面が切り替わった後の失敗応答は無視する。
      if (sessionRef.current.phase !== "learning") return;
      const message =
        err instanceof Error ? err.message : "学習状態の取得に失敗しました";
      failLearning(/timeout|タイムアウト/i.test(message) ? timeoutMessage : message);
    } finally {
      // この試行の取得だけを解除する（新しい試行のフラグを消さない）。
      if (statusInFlight.current === attempt) {
        statusInFlight.current = null;
      }
    }
  }, [applianceId, clearPolling, clearDeadlineTimer, failLearning, timeoutMessage]);

  useEffect(() => {
    if (phase !== "learning") return;
    pollStatus();
    pollTimer.current = setInterval(pollStatus, relayMode ? 1_000 : 700);
    return () => clearPolling();
  }, [phase, pollStatus, clearPolling, relayMode]);

  const handleSave = async () => {
    const trimmedName = name.trim();
    const validName = trimmedName.length > 0 && trimmedName.length <= 100;
    const validRepeat =
      repeat !== null && repeat >= 1 && repeat <= 5;
    setNameError(validName ? null : "ボタン名を1〜100文字で入力してください");
    setRepeatError(validRepeat ? null : "送信回数は1〜5で入力してください");
    if (!validName || !validRepeat) {
      return;
    }
    if (!sessionId || !capture) {
      setErrorMessage("受信結果が見つかりません。学習をやり直してください");
      setPhase("error");
      return;
    }
    try {
      await confirmLearning.mutateAsync({
        applianceId,
        input: {
          sessionId,
          captureId: capture.captureId,
          name: trimmedName,
          repeat: repeat as number,
        },
      });
      message.success(
        relayMode
          ? "赤外線ボタンを登録しました。押すと中継役のキューに保存されます"
          : "赤外線ボタンを登録しました",
      );
      // 保存でセッションは完了しているため、停止待ちにしない。
      activeSessionRef.current = null;
      reset();
      onClose();
    } catch (err) {
      message.error(
        err instanceof Error ? err.message : "ボタンの保存に失敗しました",
      );
    }
  };

  const handleCancel = () => {
    const session = sessionToStop(sessionId, phase);
    if (session) {
      stopLearning(session);
    }
    reset();
    onClose();
  };

  const footer = (
    <Space>
      <Button onClick={handleCancel}>キャンセル</Button>
      {phase === "idle" && (
        <Button type="primary" onClick={handleStart}>
          学習を開始
        </Button>
      )}
      {phase === "learning" && (
        <Text type="secondary" style={{ fontSize: 12 }}>
          赤外線信号を待っています...
        </Text>
      )}
      {phase === "captured" && (
        <Button
          type="primary"
          loading={confirmLearning.isPending}
          onClick={handleSave}
        >
          保存
        </Button>
      )}
      {phase === "error" && (
        <Button type="primary" onClick={reset}>
          再試行
        </Button>
      )}
    </Space>
  );

  return (
    <Modal
      title="赤外線ボタンを登録"
      open={open}
      onCancel={handleCancel}
      footer={footer}
      destroyOnHidden
      width={560}
    >
      {phase === "idle" && (
        <Space direction="vertical" size="middle" style={{ width: "100%" }}>
          <Alert
            type="info"
            showIcon
            message="学習の手順"
            description={
              relayMode
                ? "中継モードです。1. 待ち時間（60秒推奨）を設定して「学習を開始」を押す。2. リモコンのボタンを赤外線受信機に向けて押す。3. 受信した信号に名前を付けて保存する。"
                : "1. タイムアウト時間を設定して「学習を開始」を押す。2. リモコンのボタンを赤外線受信機に向けて押す。3. 受信した信号に名前を付けて保存する。"
            }
          />
          <div>
            <label htmlFor="ir-learn-timeout">学習タイムアウト（秒）</label>
            <div style={{ marginTop: 4 }}>
              <InputNumber
                id="ir-learn-timeout"
                min={5}
                max={120}
                value={timeoutSeconds}
                onChange={(value) =>
                  setTimeoutSeconds(typeof value === "number" ? value : null)
                }
                style={{ width: 160 }}
              />
            </div>
            {timeoutError && <Text type="danger">{timeoutError}</Text>}
          </div>
        </Space>
      )}

      {phase === "starting" && (
        <div style={{ textAlign: "center", padding: 24 }}>
          <Spin />
          <div style={{ marginTop: 12 }}>学習を開始しています...</div>
        </div>
      )}

      {phase === "learning" && (
        <div style={{ textAlign: "center", padding: 24 }}>
          <Spin size="large" />
          <div style={{ marginTop: 16 }}>
            リモコンのボタンを押して、赤外線信号を送信してください。
          </div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            長押しによるリピート信号は登録されません。
          </Text>
        </div>
      )}

      {phase === "captured" && capture && (
        <Space direction="vertical" size="middle" style={{ width: "100%" }}>
          <Alert
            type="success"
            showIcon
            message="信号を受信しました"
            description="この信号に名前を付けて保存します。"
          />
          <Descriptions
            column={2}
            size="small"
            bordered
            items={[
              { key: "protocol", label: "プロトコル", children: capture.signal.protocol },
              { key: "bits", label: "ビット数", children: capture.signal.bits ?? "—" },
              { key: "code", label: "コード", children: capture.signal.code ?? "—" },
              { key: "address", label: "アドレス", children: capture.signal.address ?? "—" },
              { key: "command", label: "コマンド", children: capture.signal.command ?? "—" },
              { key: "carrierHz", label: "搬送波", children: `${capture.signal.carrierHz} Hz` },
            ]}
          />
          {capture.signal.raw && capture.signal.raw.length > 0 && (
            <Collapse
              size="small"
              items={[
                {
                  key: "raw",
                  label: "Raw データ (詳細)",
                  children: (
                    <Text
                      code
                      style={{ fontSize: 11, wordBreak: "break-all" }}
                    >
                      [{capture.signal.raw.join(", ")}]
                    </Text>
                  ),
                },
              ]}
            />
          )}
          <div>
            <label htmlFor="ir-learn-name">ボタン名</label>
            <div style={{ marginTop: 4 }}>
              <Input
                id="ir-learn-name"
                value={name}
                placeholder="例: 電源"
                maxLength={100}
                status={nameError ? "error" : undefined}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            {nameError && <Text type="danger">{nameError}</Text>}
          </div>
          <div>
            <label htmlFor="ir-learn-repeat">送信回数 (repeat)</label>
            <div style={{ marginTop: 4 }}>
              <InputNumber
                id="ir-learn-repeat"
                min={1}
                max={5}
                value={repeat}
                onChange={(value) =>
                  setRepeat(typeof value === "number" ? value : null)
                }
                style={{ width: 160 }}
              />
            </div>
            {repeatError && <Text type="danger">{repeatError}</Text>}
          </div>
        </Space>
      )}

      {phase === "error" && (
        <Alert
          type="error"
          showIcon
          message="学習に失敗しました"
          description={
            (errorMessage ?? "タイムアウトまたは通信エラーが発生しました。") +
            (relayMode
              ? " home-relay が動いているか、家のESP32が学習モードに入れるか確認してください。"
              : "")
          }
        />
      )}
    </Modal>
  );
}
