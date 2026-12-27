/**
 * Creating a new SPT installation. It takes long and goes on when the screen
 * that started it is left, so the run and its outcome live here and a screen
 * mounted later shows them too. There is at most one.
 */
import {
	cancelNewInstallation,
	createNewInstallation,
	type CreateNewInstallationResponse,
	type InstallationVerdict,
	type PlannedStep
} from './api/client';
import { ApiError, subscribe, type ProgressEvent } from './api/transport';
import { store } from './shellstate';

/** What the player chose, and all that is needed to continue. */
export interface Choice {
	source: string;
	target: string;
	sptVersion: string;
}

export interface RunningCreation {
	phase: 'running';
	operationId: string;
	choice: Choice;
	steps: readonly PlannedStep[];
	/** The planned step reported last, empty before the first report. */
	step: string;
	progress: ProgressEvent | null;
	/** The player asked to stop, and the run has not ended yet. */
	cancelling: boolean;
	/** What came of asking to stop. */
	note: string;
}

export interface StoppedCreation {
	phase: 'stopped';
	choice: Choice;
	steps: readonly PlannedStep[];
	cancelled: boolean;
	message: string;
	code: string;
}

export type Creation =
	| { phase: 'idle' }
	| RunningCreation
	| StoppedCreation
	| { phase: 'done'; result: CreateNewInstallationResponse };

export type StepState = 'done' | 'current' | 'waiting';

const CANCELLED = 'INSTALLATION_CANCELLED';

const creation = store<Creation>({ phase: 'idle' });

export const getCreation = creation.get;
export const subscribeCreation = creation.subscribe;

/** Changes the run `operationId`, unless it has ended meanwhile. */
function updateRun(operationId: string, change: Partial<RunningCreation>): void {
	const current = creation.get();
	if (current.phase === 'running' && current.operationId === operationId) {
		creation.set({ ...current, ...change });
	}
}

/** Creates the installation, or continues an unfinished one. Never rejects. */
export async function startCreation(
	choice: Choice,
	steps: readonly PlannedStep[]
): Promise<void> {
	if (creation.get().phase === 'running') {
		return;
	}
	const operationId = crypto.randomUUID();
	creation.set({
		phase: 'running',
		operationId,
		choice,
		steps,
		step: '',
		progress: null,
		cancelling: false,
		note: ''
	});
	let unsubscribe: (() => void) | undefined;
	try {
		unsubscribe = await subscribe(operationId, (progress) => {
			const planned = steps.some((step) => step.name === progress.step);
			updateRun(operationId, planned ? { progress, step: progress.step } : { progress });
		});
		const { source, target, sptVersion } = choice;
		const result = await createNewInstallation(source, target, sptVersion, operationId);
		creation.set({ phase: 'done', result });
	} catch (cause) {
		const code = cause instanceof ApiError ? cause.code : '';
		creation.set({
			phase: 'stopped',
			choice,
			steps,
			cancelled: code === CANCELLED,
			message: messageOf(cause),
			code
		});
	} finally {
		unsubscribe?.();
	}
}

/** Asks the run to stop. It ends by itself, a little later. */
export async function cancelCreation(): Promise<void> {
	const current = creation.get();
	if (current.phase !== 'running' || current.cancelling) {
		return;
	}
	const { operationId, choice } = current;
	updateRun(operationId, { cancelling: true, note: '' });
	try {
		const { message } = await cancelNewInstallation(choice.target);
		updateRun(operationId, { note: message });
	} catch (cause) {
		updateRun(operationId, { cancelling: false, note: messageOf(cause) });
	}
}

/** Forgets an outcome the player has seen; a run that is going stays. */
export function dismissCreation(): void {
	if (creation.get().phase !== 'running') {
		creation.set({ phase: 'idle' });
	}
}

export function messageOf(cause: unknown): string {
	return cause instanceof Error ? cause.message : String(cause);
}

export function stepStates(steps: readonly PlannedStep[], current: string): StepState[] {
	const at = steps.findIndex((step) => step.name === current);
	return steps.map((_step, index) => {
		if (index === at) {
			return 'current';
		}
		return index < at ? 'done' : 'waiting';
	});
}

/** Rounded up, so that something small never reads as nothing. */
export function formatSize(bytes: number): string {
	const megabytes = Math.ceil(bytes / 1_000_000);
	return megabytes < 1000 ? `${megabytes} MB` : `${(bytes / 1_000_000_000).toFixed(1)} GB`;
}

/** The path of the game to preselect: one that fits, else one that can be turned back, else the first. */
export function preferredGame(
	games: readonly { path: string; verdict: InstallationVerdict | null }[]
): string {
	const game =
		games.find((entry) => entry.verdict === 'fits') ??
		games.find((entry) => entry.verdict === 'newer') ??
		games.at(0);
	return game?.path ?? '';
}
