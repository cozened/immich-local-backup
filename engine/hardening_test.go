// SPDX-License-Identifier: AGPL-3.0-only
package archive

import (
 "context"
 "io"
 "os"
 "path/filepath"
 "strings"
 "testing"
 "time"
)

func TestILBRejectUnsafeNamesAndSymlinks(t *testing.T) {
 dir := t.TempDir()
 for _, name := range []string{"../escape.jpg", "folder/photo.jpg", `folder\photo.jpg`, ".hidden", "photo.jpg.json", "photo.jpg.part"} {
  if _, _, err := ResolveDestination(dir, name, "id"); err == nil { t.Fatalf("unsafe filename accepted: %q", name) }
 }
 if err := os.Symlink(t.TempDir(), filepath.Join(dir,"link")); err != nil { t.Fatal(err) }
 if _, _, err := ResolveDestination(filepath.Join(dir,"link"),"photo.jpg","id"); err == nil { t.Fatal("symlink directory accepted") }
 if err := os.Symlink(filepath.Join(dir,"missing"),filepath.Join(dir,"photo.jpg")); err != nil { t.Fatal(err) }
 if _, _, err := ResolveDestination(dir,"photo.jpg","id"); err == nil { t.Fatal("symlink file accepted") }
}

func TestILBRejectUnsafeTemplates(t *testing.T) {
 for _, template := range []string{"../{year}", "/{year}", `{year}\escape`} {
  if _, err := RenderPath(template,time.Now()); err == nil { t.Fatalf("unsafe template accepted: %s",template) }
 }
}

func TestILBChecksumMismatchNeverFinalized(t *testing.T) {
 dir := t.TempDir()
 fetch := func(ctx context.Context,id string)(io.ReadCloser,error){return io.NopCloser(strings.NewReader("damaged")),nil}
 err := DownloadToFile(context.Background(),fetch,"asset",dir,"photo.jpg",0,0,"AAAAAAAAAAAAAAAAAAAAAAAAAAA=")
 if err == nil { t.Fatal("checksum mismatch accepted") }
 if _, err := os.Stat(filepath.Join(dir,"photo.jpg")); !os.IsNotExist(err) { t.Fatal("invalid final file left behind") }
 if _, err := os.Stat(filepath.Join(dir,"photo.jpg.part")); !os.IsNotExist(err) { t.Fatal("failed partial file left behind") }
}
