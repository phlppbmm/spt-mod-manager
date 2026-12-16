/**
 * Which operations are going. A run goes on when the page that started it is
 * left, so the record lives here and a page mounted later sees it too.
 *
 * Each `begin` function returns the function that ends the operation, or null
 * when the operation must not start now.
 */
import { signal, store } from './shellstate';
import { invalidate } from './viewcache';

export interface RowOperation {
	gameDir: string;
	modId: number;
}

export interface Operations {
	syncing: boolean;
	/** An "Update all", a bulk run or an adoption is going. */
	running: boolean;
	rows: readonly RowOperation[];
}

/** Why buttons are off during an operation the page shows no progress for. */
export const CHANGING_NOTE =
	'Mods are being changed right now. Please wait until that is done.';

const operations = store<Operations>({ syncing: false, running: false, rows: [] });

export const getOperations = operations.get;
export const subscribeOperations = operations.subscribe;

const dataChanged = signal<[]>();

/** Lets the mounted page reload, whichever page started the operation. */
export const onDataChanged = dataChanged.on;

/** An operation changed the folder, so what was cached for it is stale, mounted page or not. */
export function reportChange(gameDir: string): void {
	invalidate(gameDir);
	dataChanged.emit();
}

export function changesMods(value: Operations): boolean {
	return value.running || value.rows.length > 0;
}

export function beginSync(): (() => void) | null {
	if (operations.get().syncing) {
		return null;
	}
	operations.set({ ...operations.get(), syncing: true });
	return () => operations.set({ ...operations.get(), syncing: false });
}

export function beginRun(): (() => void) | null {
	if (changesMods(operations.get())) {
		return null;
	}
	operations.set({ ...operations.get(), running: true });
	return () => operations.set({ ...operations.get(), running: false });
}

export function beginRow(gameDir: string, modId: number): (() => void) | null {
	const { running, rows } = operations.get();
	if (running || rows.some((row) => row.gameDir === gameDir && row.modId === modId)) {
		return null;
	}
	const started: RowOperation = { gameDir, modId };
	operations.set({ ...operations.get(), rows: [...rows, started] });
	return () =>
		operations.set({
			...operations.get(),
			rows: operations.get().rows.filter((row) => row !== started)
		});
}
