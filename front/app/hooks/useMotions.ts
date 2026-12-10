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

  return useMutation({
    mutationFn: ({
      motionId,
      isEnabled,
    }: {
      motionId: string;
      isEnabled: boolean;
    }) => updateMotionEnabled(motionId, isEnabled),
    onMutate: async ({ motionId, isEnabled }) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.motions });
      const previous = queryClient.getQueryData<Motion[]>(queryKeys.motions);
      queryClient.setQueryData<Motion[]>(queryKeys.motions, (current) =>
        current?.map((motion) =>
          motion.id === motionId ? { ...motion, isEnabled } : motion,
        ),
      );
      return { previous };
    },
    onError: (_error, _variables, context) => {
      // 失敗したら切り替え前の表示へ戻す。
      if (context?.previous) {
        queryClient.setQueryData(queryKeys.motions, context.previous);
      }
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.motions });
    },
  });
}
