import { apiClient } from "./client";
import type { User } from "@/types/auth";

export const usersApi = {
  /**
   * Retrieves profile for the currently authenticated user.
   * Path: GET /api/v1/auth/me
   */
  getMe: async (): Promise<User> => {
    return apiClient<User>("/api/v1/auth/me");
  },
};
