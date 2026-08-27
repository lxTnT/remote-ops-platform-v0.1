/*
 * FE012-04 POC ONLY. This interface is not registered in the production
 * manifest and is not a formal Gateway API.
 */
package org.apache.guacamole.remoteops.poc;

/** Server-side boundary for a lease-aware POC redeem response. */
public interface Fe01204LeaseRedeemer {

    Fe01204RedeemResult redeem(String ticket, String browserSession) throws Exception;
}
