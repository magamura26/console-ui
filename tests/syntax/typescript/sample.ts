#!/usr/bin/env ts-node
// sample.ts: exercises every state of the TypeScript definition
import type { Config } from "./config";

/**
 * A typed pair.
 * @template T the element type
 * @param {T} first the first value
 */
export interface Pair<T> {
  readonly first: T;
  second?: T | null;
  [key: string]: unknown;
}

enum Color { Red = 1, Green = 0xFF, Blue = 0b11 }
type Maybe<T> = T | undefined;
declare namespace Util {
  const version: string;
}
module Legacy {}

/* block comment
   over lines */
@Component({ selector: 'app-root' })
export abstract class Repo<T extends { id: number }> implements Store<T> {
  private items: Map<number, T> = new Map();
  protected static readonly LIMIT: number = 1_000;

  constructor(private readonly name: string, public flags: boolean[] = []) {
    super();
  }

  public find(id: number): T | undefined {
    return this.items.get(id) as T;
  }

  abstract save(item: T): Promise<void>;
}

function isString(x: unknown): x is string {
  return typeof x === "string" && x.length > 0;
}

const handler = async (req: Request, res: Response): Promise<void> => {
  const id = Number(req.params.id!);
  const re = /^user-(\d+)$/i;
  const m = re.exec(`user-${id}`) ?? [];
  const label = `id=${m[1] ?? 'none'} flags=${[1, 2, 3].map(n => `<${n}>`).join(",")}
  second line of the template ${ {a: 1}.a }`;
  let half = id / 2 / 3;
  if (!m.length) throw new Error("not found: " + label);
  res.send({ ok: true, half, never: null as never });
};

let tuple: [string, number] = ["a", 1];
let any1: any = <any>tuple, un: unknown = void 0, big: bigint = 10n;
for (const key of Object.keys(handler)) { console.log(key); }
export default handler;
