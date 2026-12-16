import type { CatalogEntry, LinkCandidate, LinkSuggestion, ModInfo, ModLink } from './api/client';
import { matchesSearch } from './modfilter';

export interface LinkOption extends Omit<LinkCandidate, 'reason'> {
	reason: LinkCandidate['reason'] | 'picked';
}

/** The Forge mod chosen per local mod name; a name without an entry stays unlinked. */
export type LinkChoices = ReadonlyMap<string, number>;

const RESULT_LIMIT = 8;

const REASON_TEXTS: Record<LinkOption['reason'], string> = {
	identifier: 'same identifier in its files',
	name: 'matching name',
	picked: 'picked by you'
};

export function reasonText(option: LinkOption): string {
	return REASON_TEXTS[option.reason];
}

export function versionText(latestVersion: string): string {
	return latestVersion === '' ? 'no matching version known' : `latest version ${latestVersion}`;
}

function clearMatch(suggestion: LinkSuggestion): number | null {
	return suggestion.clear && suggestion.candidates.length === 1
		? suggestion.candidates[0].mod_id
		: null;
}

export function clearCount(suggestions: readonly LinkSuggestion[]): number {
	return suggestions.filter((suggestion) => clearMatch(suggestion) !== null).length;
}

/** Selects the clear match of every mod that has one and nothing chosen yet. */
export function selectClear(
	suggestions: readonly LinkSuggestion[],
	choices: LinkChoices
): LinkChoices {
	const next = new Map(choices);
	for (const suggestion of suggestions) {
		const modId = clearMatch(suggestion);
		if (modId !== null && !next.has(suggestion.name)) {
			next.set(suggestion.name, modId);
		}
	}
	return next;
}

export function allClearSelected(
	suggestions: readonly LinkSuggestion[],
	choices: LinkChoices
): boolean {
	return suggestions.every(
		(suggestion) => clearMatch(suggestion) === null || choices.has(suggestion.name)
	);
}

/** Selects or unselects the clear matches; another mod the player picked stays chosen. */
export function toggleClear(
	suggestions: readonly LinkSuggestion[],
	choices: LinkChoices
): LinkChoices {
	if (!allClearSelected(suggestions, choices)) {
		return selectClear(suggestions, choices);
	}
	const next = new Map(choices);
	for (const suggestion of suggestions) {
		if (next.get(suggestion.name) === clearMatch(suggestion)) {
			next.delete(suggestion.name);
		}
	}
	return next;
}

/** Choosing the chosen mod again leaves the local mod unlinked. */
export function toggleChoice(choices: LinkChoices, name: string, modId: number): LinkChoices {
	const next = new Map(choices);
	if (next.get(name) === modId) {
		next.delete(name);
	} else {
		next.set(name, modId);
	}
	return next;
}

export function linksOf(
	suggestions: readonly LinkSuggestion[],
	choices: LinkChoices
): ModLink[] {
	return suggestions.flatMap(({ name }) => {
		const modId = choices.get(name);
		return modId === undefined ? [] : [{ name, mod_id: modId }];
	});
}

export function optionsOf(
	suggestion: LinkSuggestion,
	picked: CatalogEntry | undefined
): LinkOption[] {
	const { candidates } = suggestion;
	if (picked === undefined || candidates.some(({ mod_id }) => mod_id === picked.mod.id)) {
		return candidates;
	}
	const { id, name, author, detail_url } = picked.mod;
	return [
		...candidates,
		{
			mod_id: id,
			name,
			author,
			latest_version: picked.latest_version?.version ?? '',
			detail_url,
			reason: 'picked'
		}
	];
}

/** Forge mods for a search text, the ones whose name starts with it first. */
export function searchForgeMods(entries: readonly CatalogEntry[], search: string): CatalogEntry[] {
	const needle = search.trim().toLowerCase();
	if (needle === '') {
		return [];
	}
	const found = entries.filter((entry) => !entry.local && matchesSearch(entry, needle));
	const startsWithNeedle = (entry: CatalogEntry): boolean =>
		entry.mod.name.toLowerCase().startsWith(needle);
	return found
		.sort((a, b) => Number(startsWithNeedle(b)) - Number(startsWithNeedle(a)))
		.slice(0, RESULT_LIMIT);
}

/** What the dialog shows for a mod opened from its row: its suggestion, or the bare mod. */
export function suggestionFor(
	mod: ModInfo,
	suggestions: readonly LinkSuggestion[]
): LinkSuggestion {
	return (
		suggestions.find((suggestion) => suggestion.name === mod.name) ?? {
			name: mod.name,
			author: mod.author,
			installed_version: mod.version,
			source: mod.source,
			candidates: [],
			clear: false
		}
	);
}

/** The local rows whose installed mod is linked to a Forge mod that has a row of its own. */
export function linkedLocalRows(
	entries: readonly CatalogEntry[],
	installed: ReadonlyMap<number, ModInfo>
): Set<number> {
	const forgeIds = new Set(
		entries.filter((entry) => !entry.local).map((entry) => String(entry.mod.id))
	);
	return new Set(
		entries
			.filter((entry) => entry.local && forgeIds.has(installed.get(entry.mod.id)?.forge_id ?? ''))
			.map((entry) => entry.mod.id)
	);
}

export function suggestionsText(count: number): string {
	return count === 1
		? '1 mod looks like a mod on the Forge. Link it so it can get updates.'
		: `${count} mods look like mods on the Forge. Link them so they can get updates.`;
}

export function linkButtonText(count: number): string {
	if (count === 0) {
		return 'Link mods';
	}
	return count === 1 ? 'Link 1 mod' : `Link ${count} mods`;
}
