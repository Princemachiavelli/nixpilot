# Hardware support module for the Seeed reComputer Robotics J4012 (SKU 114110310) carrier board
# on NVIDIA Jetson Orin NX (JetPack 7 / L4T r39 + mainline Linux 6.18 BYOK).
#
# Configures:
#   - J19 (USB Type-C ALT Mode, usb2-2) as peripheral gadget mode on tegra-xudc (usb@3550000)
#   - All 4 USB5744T Type-A ports (usb2-1 + usb3-0) on tegra-xusb (usb@3610000)
#   - Disables devkit-only fusb301@25; enables carrier EEPROM (0x57), PCA9535 GPIO expander (0x21),
#     and MCP2518FD CAN-FD controller on spi@3230000
#   - Enables ANX7447 TCPCI UFP workaround (i2c-0 0x2c) in nixpilot.orinAndroidAuto
{
  lib,
  pkgs,
  ...
}:
{
  hardware.nvidia-jetpack.flashScriptOverrides.additionalDtbOverlays = [
    (pkgs.runCommand "SeeedReComputerRoboticsJ4012.dtbo"
      {
        nativeBuildInputs = [ pkgs.buildPackages.dtc ];
      }
      ''
        cat > seeed-robotics-j4012.dts <<'EOF'
        /dts-v1/;
        /plugin/;

        / {
          fragment@0 {
            target-path = "/";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              model = "NVIDIA Jetson Orin NX Seeed reComputer Robotics J4012";
            };
          };

          fragment@1 {
            target-path = "/bus@0/padctl@3520000/pads/usb2/lanes";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              j401_usb2_0: usb2-0 {
                status = "okay";
                #phy-cells = <0>;
              };
              j401_usb2_1: usb2-1 {
                status = "okay";
                #phy-cells = <0>;
              };
              j401_usb2_2: usb2-2 {
                status = "okay";
                #phy-cells = <0>;
              };
            };
          };

          fragment@2 {
            target-path = "/bus@0/padctl@3520000/pads/usb3/lanes";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              j401_usb3_0: usb3-0 {
                status = "okay";
                #phy-cells = <0>;
              };
              usb3-1 {
                status = "disabled";
              };
            };
          };

          fragment@3 {
            target-path = "/bus@0/padctl@3520000/ports";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              usb2-0 {
                mode = "host";
              };
              usb2-2 {
                status = "okay";
                mode = "peripheral";
                usb-role-switch;
                role-switch-default-mode = "peripheral";
              };
              usb3-1 {
                status = "disabled";
              };
            };
          };

          fragment@4 {
            target-path = "/bus@0/usb@3550000";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              status = "okay";
              phys = <&j401_usb2_2>;
              phy-names = "usb2-2";
            };
          };

          fragment@5 {
            target-path = "/bus@0/usb@3610000";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              status = "okay";
              phys = <&j401_usb2_0 &j401_usb2_1 &j401_usb3_0>;
              phy-names = "usb2-0", "usb2-1", "usb3-0";
            };
          };

          fragment@6 {
            target-path = "/bus@0/i2c@c240000/fusb301@25";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              status = "disabled";
            };
          };

          fragment@7 {
            target-path = "/bus@0/i2c@3160000";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              #address-cells = <1>;
              #size-cells = <0>;

              eeprom@57 {
                compatible = "atmel,24c02";
                reg = <0x57>;
                address-width = <0x08>;
                size = <0x100>;
              };
            };
          };

          fragment@8 {
            target-path = "/bus@0/i2c@c250000";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              status = "okay";
              #address-cells = <1>;
              #size-cells = <0>;

              gpio_xten: gpio_xten@21 {
                compatible = "nxp,pca9535";
                reg = <0x21>;
                gpio-controller;
                #gpio-cells = <2>;
                interrupt-controller;
                #interrupt-cells = <2>;
                interrupt-parent = <&gpio>;
                interrupts = <0x84 2>; /* TEGRA234_MAIN_GPIO(R, 4) IRQ_TYPE_EDGE_FALLING */
                gpio-line-names =
                  "LED_RED_3V3", "LED_BLUE_3V3",
                  "LED_GREEN_3V3", "CAN0_STBY_3V3",
                  "CAN1_STBY_3V3", "UART1_EN_3V3",
                  "CAM_VDD_EN_3V3", "AP_WAKE_BT_3V3",
                  "USB_HUB_RST_3V3", "PCIe_RST_3V3",
                  "PCIe_ETH_RST_3V3", "M2B_W_DISABLE2#_3V3",
                  "M2B_W_DISABLE1#_3V3", "M2B_DPR_3V3",
                  "M2B_PCIe_RST_3V3", "not_used";
              };
            };
          };

          fragment@9 {
            target-path = "/bus@0";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              can_clock: can_clock {
                compatible = "fixed-clock";
                #clock-cells = <0>;
                clock-frequency = <40000000>;
                clock-accuracy = <100>;
              };
            };
          };

          fragment@10 {
            target-path = "/bus@0/spi@3230000";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              #address-cells = <1>;
              #size-cells = <0>;
              status = "okay";

              spi@0 {
                compatible = "microchip,mcp2518fd";
                reg = <0x0>;
                spi-max-frequency = <2000000>;
                interrupt-parent = <&gpio>;
                interrupts = <0x94 8>; /* TEGRA234_MAIN_GPIO(Y, 4) IRQ_TYPE_LEVEL_LOW */
                clocks = <&can_clock>;
              };
            };
          };

          fragment@11 {
            target-path = "/gpio-keys";

            board_config {
              sw-modules = "kernel", "uefi";
            };

            __overlay__ {
              /* Seeed J401 v1.0 schematic sheet 21: M.2 Key-E pin 55 (PEWAKE0#) wires to
                 PCIE_WAKE (TEGRA234_MAIN_GPIO(L, 2) = 0x5a, active-low). Mainline Linux
                 pcie-tegra194 ignores L4T's downstream nvidia,pex-wake-gpios property, so
                 expose it as a KEY_WAKEUP gpio-keys wakeup-source for WoWLAN resume. */
              key-pcie-wake {
                label = "PCIe WAKE# (M.2 Key-E WoWLAN)";
                gpios = <&gpio 0x5a 1>; /* TEGRA234_MAIN_GPIO(L, 2) GPIO_ACTIVE_LOW */
                linux,input-type = <1>; /* EV_KEY */
                linux,code = <143>;     /* KEY_WAKEUP */
                wakeup-event-action = <1>; /* EV_ACT_ASSERTED */
                wakeup-source;
              };
            };
          };
        };
        EOF
        dtc -I dts -O dtb -@ seeed-robotics-j4012.dts -o $out
      ''
    )
  ];

  # On Seeed reComputer Robotics J4012 (v1.0 schematic sheets 5, 14, 21), the onboard
  # Renesas UPD720201 4-port PCIe-to-USB3.2 xHCI controller (driving M.2 Key-E Bluetooth,
  # M.2 Key-B 4G/5G USB, and 2x USB 3.2 Type-A ports) sits on PCIE3 (Tegra234 C9,
  # pcie@140c0000), sharing the GBE UPHY with PCIE2 (C7, LAN7430 GbE #2).
  # Switching ODMDATA from gbe-uphy-config-8 (C7 x2) to gbe-uphy-config-9 (C7 x1 + C9 x1)
  # matches Seeed's recomputer-orin-robotics-j401.conf and activates NVIDIA's stock
  # tegra234-p3768-0000+p3767-0000-dynamic.dtbo fragment@6 for pcie@140c0000.
  hardware.nvidia-jetpack.flashScriptOverrides.postPatch = ''
    substituteInPlace p3767.conf.common \
      --replace-fail 'ODMDATA="gbe-uphy-config-8,hsstp-lane-map-3,hsio-uphy-config-0";' \
                     'ODMDATA="gbe-uphy-config-9,hsstp-lane-map-3,hsio-uphy-config-0";'
  '';

  nixpilot.orinAndroidAuto.enableSeeedJ4012TcpciWorkaround = lib.mkDefault true;
}
