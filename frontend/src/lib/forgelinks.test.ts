import { describe, expect, it } from 'vitest';
import {
	allClearSelected,
	clearCount,
	linkButtonText,
	linkedLocalRows,
	linksOf,
	optionsOf,
	reasonText,
	searchForgeMods,
	selectClear,
	suggestionFor,
	suggestionsText,
	toggleChoice,
	toggleClear,
	versionText,
	type LinkOption
} from './forgelinks';
import type { CatalogEntry, LinkCandidate, LinkSuggestion, ModInfo } from './api/client';

function makeCandidate(modId: number, overrides: Partial<LinkCandidate> = {}): LinkCandidate {
	return {
		mod_id: modId,
		name: `Forge mod ${modId}`,
		author: 'Author',
		latest_version: '2.0.0',
		detail_url: `https://forge.example/mod/${modId}`,
		reason: 'name',
		...overrides
	};
}

function makeSuggestion(name: string, modIds: number[], clear: boolean): LinkSuggestion {
	return {
		name,
		author: 'Author',
		installed_version: '1.0.0',
		source: 'adopted',
		candidates: modIds.map((modId) => makeCandidate(modId)),
		clear
	};
}

function makeEntry(
	id: number,
	name: string,
	{ author = 'Author', local = false, version = '' } = {}
): CatalogEntry {
	return {
		mod: {
			id,
			hub_id: null,
			guid: null,
			name,
			slug: '',
			teaser: null,
			thumbnail: null,
			author,
			downloads: 0,
			detail_url: `https://forge.example/mod/${id}`,
			published_at: null,
			created_at: null,
			updated_at: null,
			favourites_count: 0,
			endorsements_count: 0,
			featured: false,
			contains_ads: false,
			contains_ai_content: false,
			category: null,
			license_name: null,
			license_link: null,
			fika_compatibility: null,
			source_links: [],
			first_seen_at: null
		},
		state: 'available',
		installed_version: null,
		latest_version:
			version === ''
				? null
				: {
						id: 1,
						mod_id: id,
						version,
						link: '',
						content_length: null,
						spt_version_constraint: '',
						downloads: 0,
						published_at: null,
						updated_at: null,
						fika_compatibility: 'unknown'
					},
		local
	};
}

function makeMod(overrides: Partial<ModInfo> = {}): ModInfo {
	return {
		name: 'some-mod',
		version: '1.0.0',
		mod_type: 'server',
		author: 'Author',
		spt_range: '',
		state: 'installed',
		commit: 'abc1234',
		date: '2026-01-01T00:00:00Z',
		forge_id: '',
		forge_version_id: '',
		guid: '',
		source: '',
		...overrides
	};
}

const ALPHA = makeSuggestion('alpha', [11], true);
const BETA = makeSuggestion('beta', [12], true);
const DOUBTFUL = makeSuggestion('doubtful', [13], false);
const SEVERAL = makeSuggestion('several', [14, 15], false);
const ALL = [ALPHA, BETA, DOUBTFUL, SEVERAL];

describe('what an option says', () => {
	it.each<{ reason: LinkOption['reason']; text: string }>([
		{ reason: 'identifier', text: 'same identifier in its files' },
		{ reason: 'name', text: 'matching name' },
		{ reason: 'picked', text: 'picked by you' }
	])('explains the reason $reason in plain words', ({ reason, text }) => {
		expect(reasonText({ ...makeCandidate(11), reason })).toBe(text);
	});

	it.each([
		{ id: 'a known version', version: '2.1.0', text: 'latest version 2.1.0' },
		{ id: 'no version', version: '', text: 'no matching version known' }
	])('names $id', ({ version, text }) => {
		expect(versionText(version)).toBe(text);
	});
});

describe('clear matches', () => {
	// `clear` with several candidates names no single mod, so nothing may be chosen for it.
	const contradictory = makeSuggestion('contradictory', [16, 17], true);

	it('count only the mods with one candidate and no doubt', () => {
		expect(clearCount([...ALL, contradictory])).toBe(2);
	});

	it('are selected, while doubtful mods and earlier choices stay as they are', () => {
		const choices = new Map([['beta', 99]]);

		const next = selectClear([...ALL, contradictory], choices);

		expect([...next]).toEqual([
			['beta', 99],
			['alpha', 11]
		]);
		expect([...choices]).toEqual([['beta', 99]]);
	});

	it.each([
		{ id: 'every clear mod is chosen', chosen: ['alpha', 'beta'], expected: true },
		{ id: 'one clear mod is not chosen', chosen: ['alpha', 'several'], expected: false }
	])('tells whether $id', ({ chosen, expected }) => {
		expect(allClearSelected(ALL, new Map(chosen.map((name) => [name, 11])))).toBe(expected);
	});

	it('are completed by the toggle while one is missing', () => {
		expect([...toggleClear(ALL, new Map([['alpha', 11]]))]).toEqual([
			['alpha', 11],
			['beta', 12]
		]);
	});

	it('are taken back by the toggle once all are chosen, without the other choices', () => {
		const choices = new Map([
			['alpha', 11],
			['beta', 12],
			['several', 15]
		]);

		expect([...toggleClear(ALL, choices)]).toEqual([['several', 15]]);
	});

	it('leave a mod the player picked instead of the clear match alone', () => {
		const choices = new Map([
			['alpha', 60],
			['beta', 12]
		]);

		expect([...toggleClear(ALL, choices)]).toEqual([['alpha', 60]]);
	});
});

describe('choosing a mod', () => {
	it.each([
		{ id: 'sets the first choice', before: [], after: [['several', 14]] },
		{ id: 'replaces another candidate', before: [['several', 15]], after: [['several', 14]] },
		{ id: 'takes the same choice back', before: [['several', 14]], after: [] }
	] as { id: string; before: [string, number][]; after: [string, number][] }[])(
		'$id',
		({ before, after }) => {
			expect([...toggleChoice(new Map(before), 'several', 14)]).toEqual(after);
		}
	);

	it('turns into links for the mods shown, and for no mod that is gone or unchosen', () => {
		const choices = new Map([
			['several', 15],
			['alpha', 11],
			['gone', 77]
		]);

		expect(linksOf(ALL, choices)).toEqual([
			{ name: 'alpha', mod_id: 11 },
			{ name: 'several', mod_id: 15 }
		]);
	});
});

describe('optionsOf', () => {
	it.each([
		{ id: 'nothing was picked', picked: undefined },
		{ id: 'the pick is a candidate already', picked: makeEntry(15, 'Forge mod 15') }
	])('lists only the candidates when $id', ({ picked }) => {
		expect(optionsOf(SEVERAL, picked)).toEqual([makeCandidate(14), makeCandidate(15)]);
	});

	it.each([
		{ id: 'its latest version', version: '3.1.0' },
		{ id: 'no version when none is known', version: '' }
	])('adds a picked mod after the candidates, with $id', ({ version }) => {
		expect(optionsOf(ALPHA, makeEntry(21, 'Picked', { author: 'Someone', version }))).toEqual([
			makeCandidate(11),
			{
				mod_id: 21,
				name: 'Picked',
				author: 'Someone',
				latest_version: version,
				detail_url: 'https://forge.example/mod/21',
				reason: 'picked'
			}
		]);
	});
});

describe('searchForgeMods', () => {
	const names = (entries: CatalogEntry[]): string[] => entries.map((entry) => entry.mod.name);

	it.each(['', '   '])('finds nothing for the empty search "%s"', (search) => {
		expect(searchForgeMods([makeEntry(1, 'Alpha')], search)).toEqual([]);
	});

	it('finds names and authors, names that start with the text first, and no local row', () => {
		const entries = [
			makeEntry(1, 'Better SAIN'),
			makeEntry(2, 'Other', { author: 'Sainsbury' }),
			makeEntry(3, 'Unrelated'),
			makeEntry(-4, 'SAIN copy', { local: true }),
			makeEntry(5, 'SAIN')
		];

		expect(names(searchForgeMods(entries, ' sain '))).toEqual(['SAIN', 'Better SAIN', 'Other']);
	});

	it('keeps the list short, without losing the best match at its end', () => {
		const entries = [
			...Array.from({ length: 20 }, (_unused, index) => makeEntry(index + 1, `A mod ${index}`)),
			makeEntry(99, 'Mod')
		];

		const found = names(searchForgeMods(entries, 'mod'));

		expect(found[0]).toBe('Mod');
		expect(found.length).toBeLessThan(entries.length);
	});
});

describe('suggestionFor', () => {
	it('returns the suggestion of exactly this mod', () => {
		expect(suggestionFor(makeMod({ name: 'beta' }), ALL)).toEqual(BETA);
	});

	it('describes a mod without a suggestion by what is installed', () => {
		const mod = makeMod({ name: 'own', version: '0.4.0', author: 'Me', source: 'own.zip' });

		expect(suggestionFor(mod, ALL)).toEqual({
			name: 'own',
			author: 'Me',
			installed_version: '0.4.0',
			source: 'own.zip',
			candidates: [],
			clear: false
		});
	});
});

describe('linkedLocalRows', () => {
	it('names only local rows linked to a Forge mod that is listed itself', () => {
		const entries = [
			makeEntry(47, 'SAIN'),
			makeEntry(-1, 'second half', { local: true }),
			makeEntry(-2, 'unlinked', { local: true }),
			makeEntry(-3, 'linked to an unlisted mod', { local: true }),
			makeEntry(-4, 'without a mod', { local: true })
		];
		const installed = new Map([
			[47, makeMod({ forge_id: '47' })],
			[-1, makeMod({ forge_id: '47' })],
			[-2, makeMod({ forge_id: '' })],
			[-3, makeMod({ forge_id: '50' })]
		]);

		expect([...linkedLocalRows(entries, installed)]).toEqual([-1]);
	});
});

describe('texts with a count', () => {
	it.each([
		{ count: 1, text: '1 mod looks like a mod on the Forge. Link it so it can get updates.' },
		{ count: 3, text: '3 mods look like mods on the Forge. Link them so they can get updates.' }
	])('say how many mods have a suggestion: $count', ({ count, text }) => {
		expect(suggestionsText(count)).toBe(text);
	});

	it.each([
		{ count: 0, text: 'Link mods' },
		{ count: 1, text: 'Link 1 mod' },
		{ count: 2, text: 'Link 2 mods' }
	])('say how many mods the button links: $count', ({ count, text }) => {
		expect(linkButtonText(count)).toBe(text);
	});
});
