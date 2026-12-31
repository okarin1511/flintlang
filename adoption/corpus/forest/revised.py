import sys
def main(args):
    if len(args)>1: raise TypeError("main() takes at most 1 argument")
    path=args[0] if args else "forest.txt"
    g=[l.rstrip("\n") for l in open(path) if l.strip()]
    R,C=len(g),len(g[0])
    total=sum(r.count("T") for r in g)
    seen=set(); q=[]
    for r in range(R):
        if g[r][0]=="T": seen.add((r,0)); q.append((r,0))
    steps=0
    while q:
        nxt=[]
        for r,c in q:
            for dr,dc in((1,0),(-1,0),(0,1),(0,-1)):
                a,b=r+dr,c+dc
                if 0<=a<R and 0<=b<C and g[a][b]=="T" and (a,b) not in seen:
                    seen.add((a,b)); nxt.append((a,b))
        if nxt: steps+=1
        q=nxt
    print(f"trees={total} burned={len(seen)} fraction={len(seen)/total:.4f} steps={steps}")
main(sys.argv[1:])
