import type { Conflict } from './api/client';

/** What installs and updates that worked still have to say, each message once. */
export function warningMessages(results: readonly { warnings: readonly Conflict[] }[]): string[] {
	return [...new Set(results.flatMap((result) => result.warnings.map(({ message }) => message)))];
}

const MOST_NAMED = 5;

/**
 * Where the files the player or the game created next to a mod are, once it left
 * the game folder; nothing when there are none. `where` names the folder, `when`
 * what brings them back.
 */
export function keptMessages(
	files: readonly string[] = [],
	where: string,
	when: string
): string[] {
	const [are, come] = files.length === 1 ? ['is', 'comes'] : ['are', 'come'];
	return aboutFiles(files, `${where} ${are} kept and ${come} back when ${when}`);
}

/** What enabling a mod could not bring back; nothing when there is no such file. */
export function notPutBackMessages(files: readonly string[] = [], where: string): string[] {
	const [are, were, their] = files.length === 1 ? ['is', 'was', 'its'] : ['are', 'were', 'their'];
	return aboutFiles(
		files,
		`${where} ${are} still kept but ${were} not put back, because ${their} folder is not there any more`
	);
}

function aboutFiles(files: readonly string[], fate: string): string[] {
	if (files.length === 0) {
		return [];
	}
	const count = files.length === 1 ? '1 file' : `${files.length} files`;
	const more = files.length > MOST_NAMED ? ` and ${files.length - MOST_NAMED} more` : '';
	return [
		`${count} you or the game created ${fate}: ${files.slice(0, MOST_NAMED).join(', ')}${more}`
	];
}
