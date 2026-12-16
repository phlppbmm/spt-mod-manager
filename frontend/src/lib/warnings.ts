import type { Conflict } from './api/client';

/** What installs and updates that worked still have to say, each message once. */
export function warningMessages(results: readonly { warnings: readonly Conflict[] }[]): string[] {
	return [...new Set(results.flatMap((result) => result.warnings.map(({ message }) => message)))];
}
