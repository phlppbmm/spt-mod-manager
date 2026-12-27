/**
 * Moving from an older installation into the open one. It takes long and goes
 * on when the screen that started it is left, so the run and its outcome live
 * here. There is at most one, and it keeps the folders it began with.
 */
import {
	applyMove,
	planMove,
	syncCatalog,
	type ApplyMoveResponse,
	type PlanMoveResponse
} from './api/client';
import { subscribe, type ProgressEvent } from './api/transport';
import { messageOf } from './newinstallation';
import { beginRun, beginSync, reportChange } from './operations';
import { store } from './shellstate';

/** What the player chose, and all that is needed to continue. */
export interface MoveJob {
	path: string;
	source: string;
	/** `replace`: the new installation has this profile, and it may be replaced. */
	profiles: readonly { id: string; name: string; replace: boolean }[];
	/** `changedSettings`: the player changed settings of the mod, which do not come along. */
	mods: readonly { id: number; name: string; changedSettings: boolean }[];
}

export type MoveOutcome = Omit<ApplyMoveResponse, 'operation_id'>;

interface Started {
	job: MoveJob;
	/** Step 0 are the profiles, step n is the nth mod. */
	step: number;
	outcome: MoveOutcome;
}

export type RunningMove = Started & {
	phase: 'running';
	progress: ProgressEvent | null;
	/** The player asked to stop; the current step is still finished. */
	stopping: boolean;
};

export type Move =
	| { phase: 'idle' }
	| RunningMove
	/** `step` is the next one; `message` is empty when the player stopped it. */
	| (Started & { phase: 'stopped'; message: string })
	| (Started & { phase: 'done' });

const NOTHING: MoveOutcome = {
	profiles: [],
	profiles_kept: [],
	backups: [],
	mods: [],
	failed: [],
	messages: []
};

/**
 * Every call says this once the settings are there. After the first call it
 * would only speak of the settings that call has just written.
 */
const SETTINGS_STAY =
	'The new installation already has settings of the SPT launcher. They stay as they are.';

const move = store<Move>({ phase: 'idle' });

export const getMove = move.get;
export const subscribeMove = move.subscribe;

function updateRun(change: Partial<RunningMove>): void {
	const current = move.get();
	if (current.phase === 'running') {
		move.set({ ...current, ...change });
	}
}

/** Moves what `job` names. Never rejects. */
export async function startMove(job: MoveJob): Promise<void> {
	await run({ job, step: 0, outcome: NOTHING });
}

/** Does what a stopped move has left, beginning with the step that failed. */
export async function continueMove(): Promise<void> {
	const current = move.get();
	if (current.phase === 'stopped') {
		await run(current);
	}
}

/** Lets the move end after the current step. */
export function stopMove(): void {
	updateRun({ stopping: true });
}

/** Forgets an outcome the player has seen; a move that is going stays. */
export function dismissMove(): void {
	if (move.get().phase !== 'running') {
		move.set({ phase: 'idle' });
	}
}

async function run({ job, step, outcome }: Started): Promise<void> {
	const finish = beginRun();
	if (finish === null) {
		return;
	}
	let message = '';
	move.set({ phase: 'running', job, step, outcome, progress: null, stopping: false });
	try {
		while (step <= job.mods.length && !isStopping()) {
			updateRun({ step, outcome, progress: null });
			outcome = joined(outcome, await apply(job, step), step);
			step += 1;
		}
	} catch (cause) {
		message = messageOf(cause);
	}
	move.set(
		step > job.mods.length
			? { phase: 'done', job, step, outcome }
			: { phase: 'stopped', job, step, outcome, message }
	);
	finish();
	reportChange(job.path);
}

function isStopping(): boolean {
	const current = move.get();
	return current.phase === 'running' && current.stopping;
}

function apply({ path, source, profiles, mods }: MoveJob, step: number): Promise<ApplyMoveResponse> {
	const choice =
		step === 0
			? {
					profiles: profiles.map(({ id }) => id),
					replaceProfiles: profiles.filter(({ replace }) => replace).map(({ id }) => id)
				}
			: { mods: [mods[step - 1].id] };
	return withProgress(
		(progress) => updateRun({ progress }),
		(operationId) => applyMove(path, source, choice, operationId)
	);
}

function joined(before: MoveOutcome, now: MoveOutcome, step: number): MoveOutcome {
	const messages = now.messages.filter((message) => step === 0 || message !== SETTINGS_STAY);
	return {
		profiles: [...before.profiles, ...now.profiles],
		profiles_kept: [...before.profiles_kept, ...now.profiles_kept],
		backups: [...before.backups, ...now.backups],
		mods: [...before.mods, ...now.mods],
		failed: [...before.failed, ...now.failed],
		messages: [...new Set([...before.messages, ...messages])]
	};
}

async function withProgress<T>(
	onProgress: (event: ProgressEvent) => void,
	start: (operationId: string) => Promise<T>
): Promise<T> {
	const operationId = crypto.randomUUID();
	const unsubscribe = await subscribe(operationId, onProgress);
	try {
		return await start(operationId);
	} finally {
		unsubscribe();
	}
}

/** Updates the mod list, and returns why that did not work, empty when it did. */
export async function refreshModList(path: string): Promise<string> {
	const finish = beginSync();
	if (finish === null) {
		return 'The mod list is being updated right now, so new versions may still be missing here.';
	}
	try {
		await syncCatalog(path);
		reportChange(path);
		return '';
	} catch (cause) {
		return `The mod list could not be updated, so new versions may be missing here. ${messageOf(cause)}`;
	} finally {
		finish();
	}
}

/** Plans with a fresh mod list where possible; `listNote` says when it is not fresh. */
export async function planFrom(
	path: string,
	source: string,
	onProgress: (event: ProgressEvent) => void
): Promise<{ plan: PlanMoveResponse; listNote: string }> {
	const listNote = await refreshModList(path);
	const plan = await withProgress(onProgress, (operationId) =>
		planMove(path, source, operationId)
	);
	return { plan, listNote };
}
