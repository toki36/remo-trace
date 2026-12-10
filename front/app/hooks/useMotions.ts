import { useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { Motion } from "~/types/backendApi";
import {
  request,
  updateMotionEnabled,
} from "~/services/backendApiClient";
import { queryKeys } from "./queryKeys";

export function useMotions() {
  return useQuery({
    queryKey: queryKeys.motions,
    queryFn: async () => {
      const data = await request<{ motions: Motion[] }>("/api/motions");
      return data.motions;
    },
    staleTime: 5 * 60_000,
  });
}

export function useUpdateMotionEnabled() {
  const queryClient = useQueryClient();
  // 同時に変更中の行がある間は再取得しない。再取得が別の行の
  // 楽観表示を古い値へ戻すのを防ぐ。
  const inFlight = useRef(0);

  return useMutation({
    mutationFn: ({
      motionId,
      isEnabled,
    }: {
      motionId: string;
      isEnabled: boolean;
    }) => updateMotionEnabled(motionId, isEnabled),
    onMutate: async ({ motionId, isEnabled }) => {
      inFlight.current += 1;
      await queryClient.cancelQueries({ queryKey: queryKeys.motions });
      const previousEnabled = queryClient
        .getQueryData<Motion[]>(queryKeys.motions)
        ?.find((motion) => motion.id === motionId)?.isEnabled;
      queryClient.setQueryData<Motion[]>(queryKeys.motions, (current) =>
        current?.map((motion) =>
          motion.id === motionId ? { ...motion, isEnabled } : motion,
        ),
      );
      return { motionId, previousEnabled };
    },
    onError: (_error, _variables, context) => {
      // 失敗した行だけを切り替え前へ戻す。同時に変更中の別の行は巻き戻さない。
      if (!context || context.previousEnabled === undefined) return;
      const { motionId, previousEnabled } = context;
      queryClient.setQueryData<Motion[]>(queryKeys.motions, (current) =>
        current?.map((motion) =>
          motion.id === motionId
            ? { ...motion, isEnabled: previousEnabled }
            : motion,
        ),
      );
    },
    onSettled: () => {
      inFlight.current = Math.max(0, inFlight.current - 1);
      if (inFlight.current === 0) {
        queryClient.invalidateQueries({ queryKey: queryKeys.motions });
      }
    },
  });
}
