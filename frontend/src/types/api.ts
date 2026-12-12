/**
 * General API Communication Types.
 */

export interface ApiErrorDetail {
  detail: string;
  code?: string;
}

export class ApiError extends Error {
  public status: number;
  public code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export interface PaginationParams {
  skip?: number; // default 0
  limit?: number; // default 50, max 100
}
