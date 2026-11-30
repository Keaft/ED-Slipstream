# For NixOS: a Python with tkinter (the in-game overlay window needs it) plus the X11 libraries
# used to let mouse clicks pass through the overlay to the game. ./run.sh uses this automatically.
{ pkgs ? import <nixpkgs> {} }:
pkgs.mkShell {
  packages = [ (pkgs.python3.withPackages (ps: [ ps.tkinter ])) ];
  LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [
    (pkgs.libx11 or pkgs.xorg.libX11)
    (pkgs.libxext or pkgs.xorg.libXext)
  ];
}
