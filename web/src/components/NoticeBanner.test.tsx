import { render } from "@testing-library/react";
import { I18nProvider } from "../i18n/I18n";
import { NoticeBanner } from "./NoticeBanner";

describe("NoticeBanner", () => {
  it("shows nothing yet, for the owner or anyone else", () => {
    for (const owner of [true, false]) {
      const { container, unmount } = render(
        <I18nProvider lang="en">
          <NoticeBanner owner={owner} onOpenLearn={vi.fn()} />
        </I18nProvider>,
      );
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
  });
});
