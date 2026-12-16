/**
 * The one place that names the fields of the return to the setup state. The
 * design describes what the plan and the result report, not how the fields are
 * called, so aligning them with the backend is a change of this file only.
 */

export interface RestorePlan {
	available: boolean;
	reason: string;
	date: string | null;
	mods_removed: string[];
	mods_restored: string[];
	profiles: string[];
	profiles_removed: string[];
}

export function restorePlan(overrides: Partial<RestorePlan> = {}): RestorePlan {
	return {
		available: true,
		reason: '',
		date: '2026-03-04T12:00:00Z',
		mods_removed: [],
		mods_restored: [],
		profiles: [],
		profiles_removed: [],
		...overrides
	};
}

export function restoreResult(): { notice: string; version: string; backups: string[] } {
	return { notice: '', version: '4.1.0', backups: [] };
}
