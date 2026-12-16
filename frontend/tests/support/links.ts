/**
 * A stand-in backend for linking mods to the Forge, for tests that mount the
 * mods page. `link_mods` and `unlink_mod` change the mods and suggestions it
 * holds, so a test reads on the page what the next load brings.
 */

import { screen, waitFor, within } from '@testing-library/svelte';
import { expect } from 'vitest';

import type {
	CatalogEntry,
	LinkCandidate,
	LinkSuggestion,
	ModInfo,
	ModLink
} from '$lib/api/client';

import {
	catalogEntry,
	catalogMod,
	catalogVersion,
	launchStatus,
	modInfo,
	statusReport
} from './factories';
import { rpc } from './rpc';

export interface LinkBackend {
	catalog: CatalogEntry[];
	mods: ModInfo[];
	suggestions: LinkSuggestion[];
	notice: string;
}

export interface Gate {
	opened: Promise<void>;
	open: () => void;
}

export function createGate(): Gate {
	let open: () => void = () => undefined;
	const opened = new Promise<void>((resolve) => {
		open = resolve;
	});
	return { opened, open };
}

export function candidate(
	modId: number,
	name: string,
	overrides: Partial<LinkCandidate> = {}
): LinkCandidate {
	return {
		mod_id: modId,
		name,
		author: `Author of ${name}`,
		latest_version: '2.0.0',
		detail_url: `https://sp-mod.com/mod/${modId}`,
		reason: 'name',
		...overrides
	};
}

/** A suggestion that is clear when it has one candidate. */
export function suggestion(
	name: string,
	candidates: LinkCandidate[],
	overrides: Partial<LinkSuggestion> = {}
): LinkSuggestion {
	return {
		name,
		author: 'Local Author',
		installed_version: '1.0.0',
		source: '',
		candidates,
		clear: candidates.length === 1,
		...overrides
	};
}

export function forgeRow(id: number, name: string, overrides: Partial<CatalogEntry> = {}): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({ id, name, author: `Author of ${name}` }),
		latest_version: catalogVersion({ mod_id: id, version: '2.0.0' }),
		...overrides
	});
}

/** The row the backend makes up for an installed mod the Forge rows do not show. */
export function localRow(id: number, name: string): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({ id, name, author: 'Local Author', detail_url: '' }),
		state: 'installed',
		installed_version: '1.0.0',
		latest_version: null,
		local: true
	});
}

export function unlinkedMod(name: string, overrides: Partial<ModInfo> = {}): ModInfo {
	return modInfo({ name, author: 'Local Author', forge_id: '', forge_version_id: '', ...overrides });
}

/** Answers every call the mods page makes; the returned object can be changed at any time. */
export function stubLinkBackend(initial: Partial<LinkBackend> = {}): LinkBackend {
	const backend: LinkBackend = {
		catalog: [],
		mods: [],
		suggestions: [],
		notice: '',
		...initial
	};
	const settle = (name: string, forgeId: string): void => {
		backend.mods = backend.mods.map((mod) =>
			mod.name === name ? { ...mod, forge_id: forgeId } : mod
		);
		backend.suggestions = backend.suggestions.filter((entry) => entry.name !== name);
	};
	rpc.returns('status', statusReport());
	rpc.returns('launch_status', launchStatus());
	rpc.returns('sync_catalog', {
		new_mods: 0,
		updated_mods: 0,
		new_versions: 0,
		updated_versions: 0,
		pages: 1,
		full: false,
		operation_id: 'op'
	});
	rpc.returns('list_favorites', { mod_ids: [] });
	rpc.handle('browse_catalog', () => backend.catalog);
	rpc.handle('list_mods', () => backend.mods);
	rpc.handle('suggest_links', () => ({
		suggestions: backend.suggestions,
		notice: backend.notice
	}));
	rpc.handle('link_mods', (payload) => {
		const { links } = payload as { links: ModLink[] };
		links.forEach(({ name, mod_id }) => settle(name, String(mod_id)));
		return backend.mods.filter((mod) => links.some(({ name }) => name === mod.name));
	});
	rpc.handle('unlink_mod', (payload) => {
		const { name } = payload as { name: string };
		settle(name, '');
		return backend.mods.find((mod) => mod.name === name);
	});
	return backend;
}

/** Gives everything that is able to go on the time to do so. */
export async function settle(): Promise<void> {
	for (let turn = 0; turn < 20; turn += 1) {
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
}

/** Waits until the page shows its rows and the first catalog sync is over. */
export async function pageReady(): Promise<void> {
	await waitFor(() => {
		expect(screen.getByRole('button', { name: 'Sync catalog' })).toBeEnabled();
	});
	await settle();
}

export function rowOf(name: string): HTMLElement {
	const row = screen.getByRole('checkbox', { name: `Select ${name}` }).closest('[role="row"]');
	return row as HTMLElement;
}

/** A button of the dialog that is open. */
export function dialogButton(name: string): HTMLElement {
	return within(screen.getByRole('dialog')).getByRole('button', { name });
}
