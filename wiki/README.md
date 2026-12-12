# Wiki source

Markdown source for the project's GitHub Wiki. Edit here (reviewable in pull requests), then publish:

1. On GitHub open the repo's **Wiki** tab and click **Create the first page** once (this creates the wiki repository), then save.
2. Publish these files:
```bash
git clone https://github.com/imranr979-lab/Agentic-travel-planner.wiki.git
cp wiki/*.md Agentic-travel-planner.wiki/        # copy everything except this README
rm Agentic-travel-planner.wiki/README.md
cd Agentic-travel-planner.wiki
git add . && git commit -m "Publish wiki" && git push
```
`Home.md` is the wiki landing page and `_Sidebar.md` is the navigation.
